#!/usr/bin/env python3
"""End-to-end test of the receipt daemon and the restore on a private terminal server.

usage: live-test.py [--keep]

It leaves the user's own terminal windows, Claude Code sessions, swarms and proxy alone:
- the terminal server runs under its own app id on an Xvfb display, so its windows stay
  off the desktop;
- its tabs start from the real terminal server's environment with a stub claude and a stub
  agent-resume first on PATH (checked through an interactive zsh before anything runs), and
  with HISTFILE, XDG_STATE_HOME and TMUX_TMPDIR in a scratch directory;
- the swarm is a tmux server in that scratch TMUX_TMPDIR;
- the lead that ran through the proxy is restored only as a dry run, because restore-tab.sh's
  proxy mode sources proxy-codex.sh, which restarts the user's proxy when its health check
  fails.
The scratch directory is removed at the end unless --keep is given.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
TESTS = Path(__file__).absolute().parent
SCRIPTS = TESTS.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import terminal_receipt as tr  # noqa: E402
import gi  # noqa: E402
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, Gio  # noqa: E402

tabs = tr.load_script('tab-in-window.py')
U1 = '00000000-0000-4000-8000-0000000000a1'
U2 = '00000000-0000-4000-8000-0000000000a2'
U3 = '00000000-0000-4000-8000-0000000000a3'
SOCKET = 'claude-swarm-crdtest'
APP = f'org.gnome.Terminal.CrashResumeLive{os.getpid()}'
failures = []


def check(condition, what):
    print(('ok    ' if condition else 'FAIL  ') + what, flush=True)
    if not condition:
        failures.append(what)


def wait_for(predicate, what, limit=30):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.3)
    check(False, f'{what} (gave up after {limit} s)')
    return None


class Live:
    def __init__(self, keep):
        self.keep = keep
        self.scratch = Path(tempfile.mkdtemp(prefix='crash-resume-live-'))
        self.procs = []
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.server = None
        self.daemon = None

    # -- setup ------------------------------------------------------------------------

    def environment(self):
        real = tr.TerminalWatch(self.bus).server_identity()
        if real is None:
            sys.exit('live-test: the base environment comes from the running gnome-terminal-server, which is not running')
        env = {}
        for item in Path(f'/proc/{real[0]}/environ').read_bytes().split(b'\0'):
            key, sep, value = item.partition(b'=')
            if sep:
                env[key.decode()] = value.decode()
        env.pop('WAYLAND_DISPLAY', None)
        stubs = self.scratch / 'stubs'
        stubs.mkdir()
        subprocess.run(['gcc', '-O1', '-o', str(stubs / 'claude'), str(TESTS / 'stubs' / 'claude-stub.c')], check=True)
        shutil.copy(TESTS / 'stubs' / 'agent-resume', stubs / 'agent-resume')
        for name in ('logs', 'state', 'tmux', 'receipts'):
            (self.scratch / name).mkdir()
        (self.scratch / 'tmux').chmod(0o700)
        display = next(n for n in range(90, 200) if not Path(f'/tmp/.X11-unix/X{n}').exists())
        env.update(DISPLAY=f':{display}', GDK_BACKEND='x11', PATH=f'{stubs}:{env["PATH"]}',
                   HISTFILE=str(self.scratch / 'zsh_history'), XDG_STATE_HOME=str(self.scratch / 'state'),
                   TMUX_TMPDIR=str(self.scratch / 'tmux'), CRASH_RESUME_STUB_LOG=str(self.scratch / 'logs' / 'stub.log'),
                   CRASH_RESUME_STUB_SOCKET=SOCKET)
        self.env, self.display = env, display
        found = subprocess.run(['zsh', '-i', '-c', 'whence -p claude agent-resume'], env=env, capture_output=True,
                               text=True, stdin=subprocess.DEVNULL).stdout.split()
        if found != [str(stubs / 'claude'), str(stubs / 'agent-resume')]:
            sys.exit(f'live-test: an interactive zsh in the test environment finds {found}, not the stubs; stopping')
        print(f'scratch {self.scratch}, display :{display}, stubs first on PATH after ~/.zshrc', flush=True)

    def spawn(self, argv, log, env=None):
        process = subprocess.Popen(argv, env=env or self.env, stdin=subprocess.DEVNULL,
                                   stdout=open(self.scratch / 'logs' / log, 'a'), stderr=subprocess.STDOUT,
                                   start_new_session=True)
        self.procs.append(process)
        return process

    def start_server(self):
        self.server = self.spawn(['/usr/libexec/gnome-terminal-server', '--app-id', APP], 'server.log')
        wait_for(lambda: tr.TerminalWatch(self.bus, APP).server_identity(), 'the test terminal server is on the bus')

    def start_daemon(self):
        self.daemon = self.spawn([sys.executable, '-I', '-B', str(SCRIPTS / 'crash-resume-indicator.py'), '--no-indicator',
                                  '--bus-name', APP, '--state-dir', str(self.scratch / 'receipts'), '--interval', '1'],
                                 'daemon.log')

    def stop_daemon(self):
        self.daemon.send_signal(signal.SIGTERM)
        self.daemon.wait(10)

    def tab(self, cwd, argv, window=None, active=False):
        return tabs.create_tab(self.bus, cwd, argv, window_from_screen=window, active=active, bus_name=APP)

    def focus_all(self, server_pid):
        windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--pid', str(server_pid)], env=self.env,
                                 capture_output=True, text=True).stdout.split()
        for window in windows:
            subprocess.run(['xdotool', 'windowfocus', '--sync', window], env=self.env, check=False)
            time.sleep(0.4)
        return windows

    # -- reading --------------------------------------------------------------------------

    def current(self):
        return tr.ReceiptStore(self.scratch / 'receipts').read()

    def archives(self):
        return tr.ReceiptStore(self.scratch / 'receipts').archives()

    @staticmethod
    def tab_kinds(receipt):
        """Each window's tab kinds, sorted by window size, for comparing layouts."""
        return sorted(([t['kind'] for t in w['tabs']] for w in receipt.get('windows', ())), key=len, reverse=True)

    def terminal_text(self, server_pid, frame_tabs, index):
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if app is None or app.get_process_id() != server_pid:
                continue
            for j in range(app.get_child_count()):
                frame = app.get_child_at_index(j)
                tab_list = tr.TerminalWatch._tab_list(frame)
                if tab_list is None or tab_list.get_child_count() != frame_tabs:
                    continue
                stack = [tab_list.get_child_at_index(index)]
                while stack:
                    node = stack.pop()
                    if node.get_role_name() == 'terminal':
                        return Atspi.Text.get_text(node, 0, Atspi.Text.get_character_count(node))
                    stack.extend(node.get_child_at_index(k) for k in range(node.get_child_count()))
        return ''

    # -- the test -------------------------------------------------------------------------

    def run(self):
        self.environment()
        self.spawn(['Xvfb', f':{self.display}', '-nolisten', 'tcp', '-screen', '0', '1600x1000x24'], 'xvfb.log')
        wait_for(lambda: Path(f'/tmp/.X11-unix/X{self.display}').exists(), 'Xvfb is up')
        self.start_server()
        server1 = tr.TerminalWatch(self.bus, APP).server_identity()[0]

        # A swarm with a teammate of each lead.
        tmux = ['tmux', '-L', SOCKET]
        subprocess.run([*tmux, 'new-session', '-d', '-s', 'claude-swarm', '-n', 'swarm-view',
                        f'exec claude --agent-id mate1@session-c0ffee01 --team-name session-c0ffee01 --resume {U3} '
                        f'--model m3 --effort high'], env=self.env, check=True)
        subprocess.run([*tmux, 'split-window', '-d', '-t', 'claude-swarm:0',
                        'exec env ANTHROPIC_BASE_URL=http://127.0.0.1:9 claude --agent-id mate2@session-c0ffee02 '
                        '--team-name session-c0ffee02 --model m4'], env=self.env, check=True)

        # Window A: a lead, a shell, a command and a swarm tab; B: a proxy lead and a shell; C: a shell.
        first = self.tab('/tmp', tr.load_script('restore-receipt.py').interactive([
            SCRIPTS / 'restore-tab.sh', 'session-c0ffee01', 'direct', '--model', 'm1', '--effort', 'high',
            '--dangerously-skip-permissions', '--resume', U1]))
        self.tab('/tmp', [], first)
        self.tab('/tmp', ['/bin/sh', '-c', 'sleep 4242'], first, active=True)
        self.tab('/tmp', [*tmux, 'attach'], first)
        second = self.tab(str(Path.home()), ['/usr/bin/env', 'ANTHROPIC_BASE_URL=http://127.0.0.1:9',
                                             'CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME=session-c0ffee02',
                                             'claude', '--model', 'm2', '--resume', U2])
        self.tab(str(Path.home()), [], second)
        self.tab('/var/tmp', [])
        wait_for(lambda: len((Path(self.env['CRASH_RESUME_STUB_LOG']).read_text()
                              if Path(self.env['CRASH_RESUME_STUB_LOG']).exists() else '').splitlines()) >= 4,
                 'the stub sessions started')

        self.start_daemon()
        first_look = wait_for(lambda: (self.current() or {}).get('windows') and self.current(), 'a first receipt')
        check(first_look and first_look['terminal']['grouping'] == 'not determinable',
              'windows that existed before the daemon, never focused, of different sizes: grouping not determinable')
        self.focus_all(server1)
        receipt = wait_for(lambda: (r := self.current()) and r['terminal'].get('grouping') == 'exact' and r,
                           'grouping exact after every window had focus')
        if not receipt:
            return
        check(self.tab_kinds(receipt) == [['claude', 'shell', 'command', 'swarm-attach'], ['claude', 'shell'], ['shell']],
              f'windows and tab order recorded: {self.tab_kinds(receipt)}')
        tabs_by_kind = {}
        for window in receipt['windows']:
            for tab in window['tabs']:
                tabs_by_kind.setdefault(tab['kind'], []).append(tab)
        leads = {t['claude']['session']: t['claude'] for t in tabs_by_kind['claude']}
        check(leads[U1]['team'] == 'session-c0ffee01' and not leads[U1]['proxy'], 'lead 1: team from restore-tab.sh, direct')
        check(leads[U2]['team'] == 'session-c0ffee02' and leads[U2]['proxy'], 'lead 2: team and proxy from its environment')
        check(tabs_by_kind['command'][0]['command']['text'] == "/bin/sh -c 'sleep 4242'", 'the command tab')
        check(tabs_by_kind['swarm-attach'][0]['swarm']['socket'] == SOCKET, 'the swarm tab')
        window_a = next(w for w in receipt['windows'] if len(w['tabs']) == 4)
        check(window_a['selected'] == 2, f'the selected tab of window A: {window_a["selected"]}')
        swarm = next(s for s in receipt['swarms'] if s['socket'] == SOCKET)
        check([(p['agent_id'], p['proxy']) for p in swarm['panes']] ==
              [('mate1@session-c0ffee01', False), ('mate2@session-c0ffee02', True)], 'the swarm panes')

        # A crash of the terminal server: every tab ends at once, the swarm outlives it.
        os.kill(server1, signal.SIGKILL)
        kept = wait_for(lambda: self.archives(), 'the receipt from before the crash is kept')
        if not kept:
            return
        path, before = kept[0]
        check(self.tab_kinds(before) == self.tab_kinds(receipt) and before['archive_reason'] == 'the terminal server ended',
              f'the kept receipt has every tab from before the crash ({before["archive_reason"]})')
        after = wait_for(lambda: (r := self.current()) and not r['terminal']['running'] and r, 'the receipt after the crash')
        check(after and after['windows'] == [] and any(s['socket'] == SOCKET for s in after['swarms']),
              'the receipt after the crash has no tabs and still the swarm')

        # Teammate 2 ends too, so the dry run has a teammate that runs and one to resume.
        mate2 = next(p['pid'] for s in before['swarms'] for p in s['panes']
                     if p.get('agent_id') == 'mate2@session-c0ffee02')
        os.kill(mate2, signal.SIGTERM)
        wait_for(lambda: not Path(f'/proc/{mate2}').exists(), 'teammate 2 ends')

        # Restore into a new terminal server.
        self.start_server()
        server2 = tr.TerminalWatch(self.bus, APP).server_identity()[0]
        restore = [sys.executable, '-I', '-B', str(SCRIPTS / 'restore-receipt.py'), str(path), '--bus-name', APP]
        dry = subprocess.run([*restore, '--dry-run'], env=self.env, capture_output=True, text=True, timeout=120).stdout
        (self.scratch / 'logs' / 'dry-run.log').write_text(dry)
        check(f'session-c0ffee01 direct --model m1 --effort high --dangerously-skip-permissions --resume {U1}' in dry,
              'dry run: lead 1 through restore-tab.sh with its flags')
        check(f'session-c0ffee02 proxy --model m2 --resume {U2}' in dry, 'dry run: lead 2 through the proxy')
        check('mate1@session-c0ffee01: already running' in dry and dry.count('would run:') == 1
              and 'agent-resume mate2@session-c0ffee02 --no-attach' in dry,
              'dry run: teammate 1 outlived the crash, teammate 2 comes back through agent-resume after its lead')
        numbers = [i for i, w in enumerate(before['windows'], 1) if len(w['tabs']) in (4, 1)]
        summary = self.scratch / 'logs' / 'restore.json'
        out = subprocess.run([*restore, *sum((['--window', str(n)] for n in numbers), []), '--summary', str(summary)],
                             env=self.env, capture_output=True, text=True, timeout=240)
        (self.scratch / 'logs' / 'restore.log').write_text(out.stdout + out.stderr)
        result = json.loads(summary.read_text())
        check((result['windows_opened'], result['tabs_opened']) == (2, 5), 'restore: windows A and C with 5 tabs')
        check([(x['session'], x['status']) for x in result['leads']] == [(U1, 'started')], 'restore: lead 1 started')
        mates = {x['agent_id']: x['status'] for x in result['teammates']}
        check(mates.get('mate1@session-c0ffee01') == 'already running', 'restore: teammate 1 outlived the crash')
        check('not running' in mates.get('mate2@session-c0ffee02', ''), 'restore: teammate 2 waits for its lead')
        check([x['session'] for x in result['leads_needing_spawn']] == [U1], 'restore: lead 1 needs a teammate spawn')
        stub = Path(self.env['CRASH_RESUME_STUB_LOG']).read_text().splitlines()
        relaunch = [line for line in stub if U1 in line and line.startswith('claude')]
        check(len(relaunch) == 2 and 'team=session-c0ffee01 proxy=none gbcache=1 claudecode=unset' in relaunch[-1]
              and relaunch[-1].endswith(f'--model m1 --effort high --dangerously-skip-permissions --resume {U1}'),
              f'the restored lead got ~/.zshrc\'s exports, its team and flags, and no tool-call variables: {relaunch[-1:]}')

        # The restored windows, read back by the daemon.
        def attached():
            return subprocess.run(['tmux', '-L', SOCKET, 'list-clients', '-F', '#{client_tty}'], env=self.env,
                                  capture_output=True, text=True).stdout.strip()
        check(bool(wait_for(attached, 'the restored swarm tab attaches to the surviving swarm server')),
              'the restored swarm tab attached to the surviving swarm server')
        self.focus_all(server2)
        again = wait_for(lambda: (r := self.current()) and r['terminal'].get('pid') == server2
                         and r['terminal'].get('grouping') == 'exact' and len(r['windows']) == 2 and r,
                         'the receipt of the restored windows')
        if again:
            check(self.tab_kinds(again) == [['claude', 'shell', 'shell', 'swarm-attach'], ['shell']],
                  f'restored tab order: {self.tab_kinds(again)}')
            restored_a = next(w for w in again['windows'] if len(w['tabs']) == 4)
            check(restored_a['selected'] == 2, 'restored window A selects the same tab')
            check(next(w for w in again['windows'] if len(w['tabs']) == 1)['tabs'][0]['cwd'] == '/var/tmp',
                  'restored shell tab in its directory')
        text = wait_for(lambda: "/bin/sh -c 'sleep 4242'" in self.terminal_text(server2, 4, 2) and 'typed',
                        'the command is typed at the prompt of the restored command tab')
        if text:
            # Enter in each restored window: the selected tab of window A has the command typed,
            # window C has an empty prompt.
            for window in self.focus_all(server2):
                subprocess.run(['xdotool', 'windowfocus', '--sync', window], env=self.env)
                subprocess.run(['xdotool', 'key', '--clearmodifiers', 'Return'], env=self.env)

            def typed_command_runs():
                procs = tr.read_procs()
                return any(p.argv == ['sleep', '4242'] and p.session in procs and procs[p.session].ppid == server2
                           for p in procs.values())
            wait_for(typed_command_runs, 'Enter runs the typed command in the restored tab')
            check(typed_command_runs(), 'the typed command runs after Enter')

        # tab-in-window.py from the command line adds a tab with the caller's environment.
        tree = subprocess.run(['busctl', '--user', 'tree', '--list', APP], capture_output=True, text=True).stdout
        window_path = next(line for line in tree.split() if '/window/' in line)
        subprocess.run([sys.executable, '-I', '-B', str(SCRIPTS / 'tab-in-window.py'), '--bus-name', APP, window_path, '/tmp',
                        'sleep', '4343'], env={**self.env, 'CRASH_RESUME_CLI_MARK': 'yes'}, check=True,
                       capture_output=True)

        def cli_tab():
            procs = tr.read_procs()
            return next((p for p in procs.values() if p.argv == ['sleep', '4343'] and p.ppid == server2), None)
        tab = wait_for(cli_tab, 'tab-in-window.py opened its tab')
        check(bool(tab) and tab.environ({'CRASH_RESUME_CLI_MARK'}).get('CRASH_RESUME_CLI_MARK') == 'yes',
              "tab-in-window.py's tab has the caller's environment")
        wait_for(lambda: sum(len(w['tabs']) for w in (self.current() or {}).get('windows', ())) == 6,
                 'the receipt has the added tab')

        # The daemon starts after a crash it did not see.
        self.stop_daemon()
        os.kill(server2, signal.SIGKILL)
        time.sleep(1)
        self.start_daemon()
        kept = wait_for(lambda: any(r.get('archive_reason', '').startswith('the daemon started') for _, r in self.archives())
                        and self.archives(), 'the receipt of a server that ended while the daemon was stopped is kept')
        if kept:
            newest = kept[0][1]
            check(newest['terminal']['pid'] == server2 and len(newest['windows']) == 2
                  and sum(len(w['tabs']) for w in newest['windows']) == 6,
                  'it is the restored state with the tab tab-in-window.py added')

    def cleanup(self):
        subprocess.run(['tmux', '-L', SOCKET, 'kill-server'], env=self.env, capture_output=True)
        for process in reversed(self.procs):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for process in self.procs:
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        # Stub sessions end with their tabs' ptys and the swarm server; end any that remain.
        for p in tr.read_procs().values():
            if p.argv[:1] == ['claude'] and any(mark in ' '.join(p.argv) for mark in (U1, U2, U3, 'c0ffee0')):
                os.kill(p.pid, signal.SIGTERM)
        if self.keep:
            print(f'kept {self.scratch}')
        else:
            shutil.rmtree(self.scratch)


def main():
    live = Live('--keep' in sys.argv)
    try:
        live.run()
    finally:
        live.cleanup()
    print(f'\n{len(failures)} failed' if failures else '\nall checks passed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
