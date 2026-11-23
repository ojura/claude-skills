#!/usr/bin/env python3
"""Bring back the windows, tabs, Claude Code sessions and tmux teammates of a receipt.

usage: restore-receipt.py <receipt.json> [--window N]... [--session UUID]... [--teammates-only]
                          [--dry-run] [--summary FILE] [--notify] [--bus-name NAME]

Without --window or --session it restores the whole receipt. --window takes a window's
number in the receipt, counted from 1 in the receipt's order (most recently focused first);
--session restores one Claude Code session in a window of its own, with the tabs that were
attached to its team's swarm. Each brings back the teammates of the leads it starts.
--teammates-only opens no tab and resumes the teammates of the chosen part of the receipt,
for when the leads run again but their teammates do not; it reports the server each swarm
runs on now.

It follows the crash-resume skill's process:
- Each window opens with all its tabs in their order, over D-Bus: the first tab makes the
  window and each further tab goes into the window that holds the first one.
- A tab gets the terminal server's environment, which every new tab starts from, and runs
  its command from an interactive zsh, so ~/.zshrc's exports and unsets apply as in a new
  tab. A lead runs as a plain session through restore-tab.sh with its team name and proxy
  choice, and with the model and effort that crash-inventory.py reads from its transcript.
- A session that runs already is left alone and its tab is not opened again.
- Before it opens a tab, it records the teammates it brings back in
  ~/.local/state/crash-resume/pending-teammates.json. The daemon keeps each of them in the
  receipts it writes until the teammate runs again, so a restore that a crash cuts short
  does not leave a receipt without its teammates.
- Teammates come back with agent-resume one at a time, after their lead runs. A teammate
  of a team that does not have a lead in the receipt starts with --caller-env, through
  with-proxy.sh when it used the proxy.
- A tab that ran another command opens with that command typed at the prompt, a tab
  attached to a swarm attaches to the server agent-resume put the swarm on, and a shell tab
  opens in its working directory.
At the end it lists the leads that read their team's mail only after they spawn a teammate.
"""
import argparse
import json
import os
import pwd
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).absolute().parent
sys.path.insert(0, str(HERE))
import terminal_receipt as tr  # noqa: E402
from gi.repository import Gio  # noqa: E402

tabs_module = tr.load_script('tab-in-window.py')
RESTORE_TAB = HERE / 'restore-tab.sh'
PREFILL = HERE / 'prefill-shell.sh'
SWARM_ATTACH = HERE / 'swarm-attach.sh'
WITH_PROXY = HERE / 'with-proxy.sh'
INVENTORY = HERE / 'crash-inventory.py'
AGENT_RESUME_SCRIPT = HERE.parent.parent / 'team-necromancy' / 'agent-resume'
EFFORT_LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
# Flags a restored lead does not keep from its old command line: its identity, which a
# plain lead does not carry, and the model and effort, which come from its transcript.
NOT_CARRIED = {'--agent-id', '--agent-name', '--team-name', '--parent-session-id', '--agent-color',
               '--agent-type', '--model', '--effort'}
ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
# A real claude takes seconds to start, and a lead started through the proxy can wait for
# the proxy to come up first. A lead that has not registered in this time, while its tab
# still runs restore-tab.sh, is reported as not confirmed and its teammates are left alone.
LEAD_START_LIMIT = 180
LIVE = ('started', 'already running')


def zsh():
    shell = pwd.getpwuid(os.getuid()).pw_shell
    return shell if os.path.basename(shell) == 'zsh' else '/usr/bin/zsh'


def interactive(argv):
    """argv run from an interactive zsh, which reads ~/.zshrc first, as a command typed in a
    new tab would be."""
    return [zsh(), '-i', '-c', '"$@"', 'zsh', *map(str, argv)]


def passthrough_flags():
    """The claude flags agent-resume forwards to a resumed session, from its own table."""
    try:
        return tr.load_script(AGENT_RESUME_SCRIPT).PASSTHROUGH_FLAGS
    except Exception as error:  # noqa: BLE001 - the restore goes on without carrying flags
        print(f"warning: cannot read agent-resume's flag table ({error}); a lead's other flags are not kept")
        return {}


def carried_flags(argv, table):
    """The launch flags of a lead that its restore keeps: those agent-resume forwards to a
    resumed session, other than NOT_CARRIED. Returns (kept, dropped)."""
    kept, dropped, i = [], [], 1
    while i < len(argv):
        token = argv[i]
        name = token.split('=', 1)[0]
        spec = table.get(name)
        valued = bool(spec and spec.valued and '=' not in token)
        if name in ('--resume', '-r'):  # its value is optional
            i += 2 if i + 1 < len(argv) and not argv[i + 1].startswith('-') else 1
        elif name in ('--continue', '-c'):
            i += 1
        elif name in NOT_CARRIED:
            i += 2 if '=' not in token else 1
        elif spec:
            kept.extend(argv[i:i + 2] if valued else [token])
            i += 2 if valued else 1
        else:
            dropped.append(token)
            i += 1
    return kept, dropped


def run(argv, log):
    """Run argv and return its status and output; log None runs it without printing."""
    if log:
        print(f'$ {shlex.join(map(str, argv))}', file=log, flush=True)
    out = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    text = ANSI.sub('', out.stdout + out.stderr)
    if log and text.strip():
        print(text.rstrip(), file=log, flush=True)
    return out.returncode, text


def inventory_facts(sessions, log):
    """crash-inventory.py's facts about sessions, by session id."""
    if not sessions:
        return {}
    out = subprocess.run([sys.executable, '-I', '-B', str(INVENTORY), '--sessions', *sorted(sessions), '--json'],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True)
    try:
        rows = json.loads(out.stdout) if out.returncode == 0 else []
    except ValueError:
        rows = []
    if out.returncode != 0:
        print(f'warning: crash-inventory.py --sessions failed with status {out.returncode}: '
              f'{out.stderr.strip()[:300]}', file=log)
    return {row['session']: row for row in rows}


# agent-resume's already_running() says a teammate runs in one of two ways: "<agent> is already running in
# pane <pane>" when it sits in the pane agent-resume chose, and "session <uuid> is live as pid <pid>" when
# it runs somewhere else, as after its team config lost the entry that names its pane.
RUNNING = re.compile(r'\bis already running\b|\bsession \S+ is live as pid \d+')
# Lines of a dry run that would write the teammate's entry in its team config or create its inbox. A
# real run writes them for a teammate that runs too, without restarting it.
RECORDS = re.compile(r'^\s*would (record|seed) ')


def dry_run_facts(text):
    """The session, socket and planned command of an agent-resume dry run, whether the teammate runs
    already, and the team config and inbox writes the run would make."""
    lines = text.splitlines()
    facts = {'session': None, 'socket': None, 'command': [], 'running': RUNNING.search(text) is not None,
             'records': [line.strip() for line in lines if RECORDS.match(line)]}
    for i, line in enumerate(lines):
        m = re.match(r'^session\s+(\S+)', line)
        if m and tr.UUID.fullmatch(m.group(1)):
            facts['session'] = m.group(1)
        m = re.match(r'^socket\s+(\S+)', line)
        if m:
            facts['socket'] = m.group(1)
        if line.startswith('command '):
            parts, j = [line[len('command'):].strip()], i
            while parts[-1].endswith('\\') and j + 1 < len(lines):
                parts[-1] = parts[-1][:-1]
                j += 1
                parts.append(lines[j].strip())
            try:
                facts['command'] = shlex.split(' '.join(parts))
            except ValueError:
                facts['command'] = ' '.join(parts).split()
    return facts


class Restore:
    def __init__(self, args):
        self.args = args
        self.receipt = json.loads(Path(args.receipt).read_text(encoding='utf-8'))
        self.log = sys.stdout
        self.stamp = time.strftime('%Y%m%d-%H%M%S')
        self.rendezvous_dir = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / 'crash-resume' / 'attach'
        self.result = {'receipt': str(args.receipt), 'started_at': tr.local_time(time.time()),
                       'windows_opened': 0, 'tabs_opened': 0, 'leads': [], 'teammates': [], 'notes': [],
                       'leads_needing_spawn': []}
        self.pending_rendezvous = {}  # file -> socket the tab was attached to
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.server_pid = (tr.TerminalWatch(self.bus, args.bus_name).server_identity() or (None,))[0]

    def note(self, text):
        self.result['notes'].append(text)
        print(f'note: {text}', file=self.log, flush=True)

    # -- selection ------------------------------------------------------------------------

    def select(self):
        windows = self.receipt.get('windows', [])
        swarms = self.receipt.get('swarms', [])
        if self.receipt.get('terminal', {}).get('grouping') == 'not determinable':
            self.note("The receipt could not tell where one window's tabs end and the next one's begin; "
                      'the windows open as the receipt split them, with every tab in its recorded order.')
        if self.args.session:
            chosen = []
            for uuid in self.args.session:
                found = [t for w in windows for t in w['tabs'] if (t.get('claude') or {}).get('session') == uuid]
                if not found:
                    sys.exit(f'restore-receipt: the receipt does not have a tab that runs session {uuid}')
                team = found[0]['claude'].get('team')
                sockets = {s['socket'] for s in swarms if any(p.get('team') == team for p in s['panes'])}
                attach = [t for w in windows for t in w['tabs']
                          if t['kind'] == 'swarm-attach' and t['swarm']['socket'] in sockets]
                chosen.append({'number': None, 'selected': 0, 'tabs': [found[0], *attach]})
            return chosen
        chosen = []
        for number in self.args.window or range(1, len(windows) + 1):
            if not 1 <= number <= len(windows):
                sys.exit(f'restore-receipt: the receipt has windows 1 to {len(windows)}, not {number}')
            window = windows[number - 1]
            chosen.append({'number': number, 'selected': window.get('selected'), 'tabs': list(window['tabs'])})
        return chosen

    def teams_of(self, windows):
        """The teams to resume teammates of: every team for the whole receipt; otherwise the
        teams of the chosen leads and of the swarms the chosen tabs were attached to."""
        swarms = self.receipt.get('swarms', [])
        if not self.args.window and not self.args.session:
            return {p['team'] for s in swarms for p in s['panes'] if p.get('agent_id') and p.get('team')}
        teams = set()
        for window in windows:
            for tab in window['tabs']:
                if tab['kind'] == 'claude' and tab['claude'].get('team'):
                    teams.add(tab['claude']['team'])
                if tab['kind'] == 'swarm-attach':
                    teams |= {p['team'] for s in swarms if s['socket'] == tab['swarm']['socket']
                              for p in s['panes'] if p.get('team')}
        return teams

    # -- planning -------------------------------------------------------------------------

    def plan_lead(self, tab, cwd, title, facts, flag_table):
        claude = tab['claude']
        session = claude['session']
        row = facts.get(session, {})
        if not row:
            self.note(f'crash-inventory.py did not find the transcript of {session} ("{title}"); its launch '
                      f'flags give the model and effort.')
        team = claude.get('team')
        if not team:
            team = 'session-' + session[:8]
            self.note(f'Lead "{title}" ({session}) ran without {tr.TEAM_VARIABLE} after a resume, so the team '
                      f'its teammates carry is not determinable from the process; it runs as {team}. '
                      f'crash-inventory.py --sessions {session} shows the evidence for its old team.')
        model = row.get('model')
        if not model or 'picker' in (row.get('model_from') or ''):
            model = tr.flag_value(claude['argv'], '--model')
            if row.get('model_from'):
                self.note(f'The model of "{title}" was last chosen in the /model picker, which records only a '
                          f'display name; it runs with its launch model {model or "(the default)"}.')
        if row:  # a transcript without a recorded effort, or with auto, runs without --effort
            effort = row.get('effort') if row.get('effort') in EFFORT_LEVELS else None
        else:
            effort = tr.flag_value(claude['argv'], '--effort')
        kept, dropped = carried_flags(claude['argv'], flag_table)
        if dropped:
            self.note(f'Lead "{title}" leaves out launch arguments that agent-resume does not forward to a '
                      f'resumed session: {shlex.join(dropped)}')
        launch_cwd = row.get('launch_directory') or claude.get('registry_cwd') or claude.get('cwd') or cwd
        if not os.path.isdir(launch_cwd):
            self.note(f'The launch directory {launch_cwd} of "{title}" does not exist any more; it starts in '
                      f'{cwd}, where claude --resume may not find the session.')
            launch_cwd = cwd
        argv = [RESTORE_TAB, team, 'proxy' if claude.get('proxy') else 'direct',
                *(['--model', model] if model else []), *(['--effort', effort] if effort else []),
                *kept, '--resume', session]
        lead = {'session': session, 'title': title, 'team': team, 'model': model, 'effort': effort,
                'proxy': bool(claude.get('proxy'))}
        return {'cwd': launch_cwd, 'argv': interactive(argv), 'title': title, 'lead': lead}

    def plan_tab(self, tab, facts, running, flag_table):
        """{"cwd", "argv", "title", "lead"} for a tab, or None to leave the tab out. An empty
        argv starts the profile's shell."""
        cwd = tab.get('cwd') if tab.get('cwd') and os.path.isdir(tab['cwd']) else str(Path.home())
        title = tr.plain_title(tab.get('title'))
        plan = {'cwd': cwd, 'argv': [], 'title': title, 'lead': None}
        if not title and (tab.get('claude') or {}).get('session'):
            title = 'session ' + tab['claude']['session'][:8]  # for the report; the tab keeps no title
        kind = tab['kind']
        if kind == 'claude':
            claude = tab['claude']
            if claude.get('agent_id') and not claude['agent_id'].startswith('team-lead@'):
                # a teammate that ran in a terminal tab instead of a tmux pane
                plan['argv'] = interactive(['agent-resume', claude['agent_id'], '--here'])
            elif not claude.get('session'):
                self.note(f'Tab "{title}" ran Claude Code without a session id the daemon could read; it '
                          f'opens as a shell in {cwd}.')
            elif claude['session'] in running:
                self.result['leads'].append({'session': claude['session'], 'title': title, 'team': claude.get('team'),
                                             'status': 'already running', 'pid': running[claude['session']]})
                return None
            else:
                return self.plan_lead(tab, cwd, title, facts, flag_table)
        elif kind == 'swarm-attach':
            if (tr.tmux(tab['swarm']['socket'], 'list-clients', '-F', '#{client_tty}') or '').strip():
                self.note(f'A client is attached to {tab["swarm"]["socket"]} already, so its tab is not opened again.')
                return None
            self.rendezvous_dir.mkdir(parents=True, exist_ok=True)
            path = self.rendezvous_dir / f'{self.stamp}-{os.getpid()}-{len(self.pending_rendezvous) + 1}'
            path.unlink(missing_ok=True)
            self.pending_rendezvous[path] = tab['swarm']['socket']
            plan['argv'] = [str(SWARM_ATTACH), str(path), tab['swarm']['socket']]
        elif kind == 'command':
            plan['argv'] = [str(PREFILL), tab['command']['text']]
        return plan

    # -- launching ------------------------------------------------------------------------

    def open_windows(self, planned):
        # The most recently focused window opens last, so it ends up in front.
        for window in reversed(planned):
            first = None
            for plan in window['tabs']:
                screen = tabs_module.create_tab(self.bus, plan['cwd'], plan['argv'], window_from_screen=first,
                                                title=plan['title'] or None, active=plan['active'],
                                                bus_name=self.args.bus_name)
                first = first or screen
                plan['screen'] = screen
                self.result['tabs_opened'] += 1
                print(f'opened {screen} in {plan["cwd"]}: {shlex.join(plan["argv"]) or "(shell)"}',
                      file=self.log, flush=True)
            self.result['windows_opened'] += 1

    def tab_leader(self, screen, procs):
        """The first process of the tab with this screen object path."""
        for p in procs.values():
            if p.ppid == self.server_pid and p.environ({'GNOME_TERMINAL_SCREEN'}).get('GNOME_TERMINAL_SCREEN') == screen:
                return p
        return None

    def wait_for_leads(self, plans):
        """Wait until each started lead's session runs, or its tab gave up: restore-tab.sh
        ends in an interactive shell when it refuses to start claude."""
        waiting = {plan['lead']['session']: plan for plan in plans}
        seen = set()  # sessions whose tab process has shown up; it can take seconds when many tabs start
        deadline = time.monotonic() + LEAD_START_LIMIT
        while waiting and time.monotonic() < deadline:
            running = tr.inventory.running_sessions()
            procs = tr.read_procs()
            for session, plan in list(waiting.items()):
                if session in running:
                    plan['lead'].update(status='started', pid=running[session])
                    del waiting[session]
                    continue
                leader = self.tab_leader(plan.get('screen'), procs)
                if leader is not None and not tr.is_shell(leader.argv):
                    seen.add(session)
                elif leader is not None:
                    plan['lead']['status'] = 'restore-tab.sh did not start claude; its tab shows why'
                    del waiting[session]
                elif session in seen:
                    plan['lead']['status'] = 'its tab closed before claude started'
                    del waiting[session]
            if waiting:
                time.sleep(0.5)
        for plan in waiting.values():
            plan['lead']['status'] = f'not running after {LEAD_START_LIMIT} s'

    # -- teammates ------------------------------------------------------------------------

    def resume_teammates(self, teams, live_teams):
        """Resume the teammates of the given teams one at a time and return {socket before
        the crash: socket now}. A dry run asks agent-resume's own dry run which teammates
        run already, as a restore does, and prints the commands a restore would run."""
        receipt_lead_teams = {t['claude'].get('team') for w in self.receipt.get('windows', []) for t in w['tabs']
                              if t['kind'] == 'claude' and not t['claude'].get('agent_id')}
        panes = [(s['socket'], p) for s in self.receipt.get('swarms', []) for p in s['panes']
                 if p.get('agent_id') and p.get('team') in teams]
        plans = []
        for old_socket, pane in panes:
            team = pane['team']
            entry = {'agent_id': pane['agent_id'], 'team': team, 'old_socket': old_socket}
            if team in live_teams:
                prefix, extra = [], []
            elif team in receipt_lead_teams:
                entry['status'] = 'its lead is in the receipt but not running; restore the lead first'
                self.result['teammates'].append(entry)
                if self.args.dry_run:
                    print(f'{entry["agent_id"]}: {entry["status"]}', file=self.log)
                continue
            else:
                # The team's lead is not coming back, so its environment cannot be read.
                prefix, extra = ([str(WITH_PROXY)] if pane.get('proxy') else []), ['--caller-env']
            base = [*prefix, 'agent-resume', pane['agent_id'], *extra, '--no-attach']
            code, text = run(interactive([*base, '--dry-run']), None if self.args.dry_run else self.log)
            plans.append((entry, base, code, dry_run_facts(text)))
        facts = inventory_facts({dry['session'] for *_, dry in plans if dry['session']}, self.log)
        sockets = {}
        for entry, base, code, dry in plans:
            if code != 0:
                entry['status'] = f'agent-resume --dry-run failed with status {code}'
            elif dry['running']:
                entry.update(status='already running', socket=dry['socket'])
                sockets.setdefault(entry['old_socket'], dry['socket'])
                if dry['records']:
                    # The teammate runs, but its team config lacks its entry or its inbox, so its lead's
                    # messages do not reach it. agent-resume writes both and leaves the process alone.
                    if self.args.dry_run:
                        entry['config'] = 'would be written'
                    else:
                        written, _ = run(interactive(base), self.log)
                        entry['config'] = 'written' if written == 0 else f'agent-resume failed with status {written}'
            if 'status' in entry:
                self.result['teammates'].append(entry)
                if self.args.dry_run:
                    config = f'; its team config entry {entry["config"]}' if 'config' in entry else ''
                    print(f'{entry["agent_id"]}: {entry["status"]}{config}', file=self.log)
                continue
            row = facts.get(dry['session'] or '', {})
            model, effort = tr.flag_value(dry['command'], '--model'), tr.flag_value(dry['command'], '--effort')
            flags = []
            if row.get('model') and 'picker' not in (row.get('model_from') or '') and row['model'] != model:
                model = row['model']
                flags += ['--model', model]
            if row.get('effort') in EFFORT_LEVELS and row['effort'] != effort:
                effort = row['effort']
                flags += ['--effort', effort]
            if self.args.dry_run:
                print(f'would run: {shlex.join(interactive([*base, *flags]))}', file=self.log)
                continue
            self.result['teammates'].append(entry)
            code, _ = run(interactive([*base, *flags]), self.log)
            entry.update(session=dry['session'], socket=dry['socket'], model=model, effort=effort,
                         status='resumed' if code == 0 else f'agent-resume failed with status {code}')
            if code == 0 and dry['socket']:
                sockets.setdefault(entry['old_socket'], dry['socket'])
        return sockets

    def settle_rendezvous(self, sockets, reason=None):
        """Tell each waiting swarm tab which server to attach to, or why it cannot."""
        for path, old in list(self.pending_rendezvous.items()):
            if reason is None and old in sockets:
                answer = sockets[old]
            elif reason is None and tr.tmux(old, 'has-session') is not None:
                answer = old  # the server outlived the crash and nothing on it needed resuming
            else:
                answer = f'failed: {reason or "this restore did not resume any of its teammates"}'
            path.write_text(answer + '\n')
            del self.pending_rendezvous[path]

    # -- the whole run --------------------------------------------------------------------

    def agent_ids(self, teams):
        return [p['agent_id'] for s in self.receipt.get('swarms', []) for p in s['panes']
                if p.get('agent_id') and p.get('team') in teams]

    def note_unlisted_swarms(self, windows):
        """Tell about tabs attached to a swarm that the receipt does not list, and name the
        newest other receipt that lists its teammates."""
        listed = {s['socket'] for s in self.receipt.get('swarms', []) if any(p.get('agent_id') for p in s['panes'])}
        missing = sorted({t['swarm']['socket'] for w in windows for t in w['tabs']
                          if t['kind'] == 'swarm-attach' and t['swarm']['socket'] not in listed})
        if not missing:
            return
        store = tr.ReceiptStore()
        others = sorted(store.archives() + store.saves(), key=lambda item: item[1].get('taken_epoch', 0), reverse=True)
        here = Path(self.args.receipt).absolute()
        for socket in missing:
            source = next((path for path, r in others if path.absolute() != here and any(
                s['socket'] == socket and any(p.get('agent_id') for p in s['panes']) for s in r.get('swarms', ()))), None)
            self.note(f'A tab was attached to swarm {socket}, but this receipt does not list its teammates, so they '
                      f'are not resumed. ' + (f'{source} lists them: restore-receipt.py {source} --teammates-only'
                                              if source else 'Neither does any other receipt.'))

    def run_teammates_only(self, windows, teams):
        """Resume the teammates of the chosen part of the receipt without opening tabs; a
        teammate's team counts as live when the receipt's lead of that team runs now."""
        running = tr.inventory.running_sessions()
        live = {t['claude']['team'] for w in windows for t in w['tabs']
                if t['kind'] == 'claude' and not t['claude'].get('agent_id') and t['claude'].get('team')
                and t['claude'].get('session') in running}
        print(f'resuming the teammates of {len(teams)} teams without opening tabs', file=self.log, flush=True)
        if not self.args.dry_run:
            tr.PendingTeammates().add(self.args.receipt, self.agent_ids(teams))
        sockets = self.resume_teammates(teams, live)
        self.result['swarms_now'] = sockets
        with_mates = {t['team'] for t in self.result['teammates'] if t.get('status') == 'resumed'}
        self.result['leads_needing_spawn'] = [
            {'session': t['claude']['session'], 'title': tr.plain_title(t.get('title')), 'team': t['claude']['team']}
            for w in windows for t in w['tabs'] if t['kind'] == 'claude' and t['claude'].get('team') in with_mates
            and not t['claude'].get('agent_id') and t['claude'].get('session') in running]
        return self.result

    def run(self):
        windows = self.select()
        if self.args.teammates_only:
            self.note_unlisted_swarms(windows)
            return self.run_teammates_only(windows, self.teams_of(windows))
        flag_table = passthrough_flags()
        running = tr.inventory.running_sessions()
        sessions = {t['claude']['session'] for w in windows for t in w['tabs']
                    if t['kind'] == 'claude' and t['claude'].get('session')}
        facts = inventory_facts(sessions, self.log)
        planned = []
        for window in windows:
            plans = []
            for index, tab in enumerate(window['tabs']):
                plan = self.plan_tab(tab, facts, running, flag_table)
                if plan is not None:
                    plan['active'] = index == window.get('selected')
                    plans.append(plan)
            if plans:
                planned.append({'number': window['number'], 'tabs': plans})
        teams = self.teams_of(windows)
        self.note_unlisted_swarms(windows)
        if not self.args.dry_run:
            tr.PendingTeammates().add(self.args.receipt, self.agent_ids(teams))
        leads = [p for w in planned for p in w['tabs'] if p['lead']]
        print(f'restoring {len(planned)} windows with {sum(len(w["tabs"]) for w in planned)} tabs and '
              f'{len(leads)} leads, and the teammates of {len(teams)} teams', file=self.log, flush=True)
        if self.args.dry_run:
            for window in planned:
                print(f'window {window["number"] or "for the session"}:', file=self.log)
                for plan in window['tabs']:
                    print(f'  tab in {plan["cwd"]}{" (selected)" if plan["active"] else ""}: '
                          f'{shlex.join(plan["argv"]) or "(shell)"}', file=self.log)
            live = {p['lead']['team'] for p in leads} | {
                lead['team'] for lead in self.result['leads'] if lead['status'] == 'already running'}
            self.resume_teammates(teams, live)
            return self.result
        # The user may have resumed sessions by hand while this was being prepared.
        running = tr.inventory.running_sessions()
        for window in planned:
            for plan in [p for p in window['tabs'] if p['lead'] and p['lead']['session'] in running]:
                window['tabs'].remove(plan)
                self.result['leads'].append({**plan['lead'], 'status': 'already running',
                                             'pid': running[plan['lead']['session']]})
        planned = [w for w in planned if w['tabs']]
        leads = [p for w in planned for p in w['tabs'] if p['lead']]
        try:
            self.open_windows(planned)
            self.result['leads'].extend(p['lead'] for p in leads)
            self.wait_for_leads(leads)
            live = {lead['team'] for lead in self.result['leads'] if lead.get('status') in LIVE}
            sockets = self.resume_teammates(teams, live)
            self.settle_rendezvous(sockets)
            with_mates = {t['team'] for t in self.result['teammates'] if t.get('status') in ('resumed', 'already running')}
            self.result['leads_needing_spawn'] = [
                {'session': lead['session'], 'title': lead['title'], 'team': lead['team']}
                for lead in self.result['leads'] if lead.get('status') == 'started' and lead['team'] in with_mates]
        finally:
            if self.pending_rendezvous:
                self.settle_rendezvous({}, reason='the restore stopped before it resumed the swarm')
        return self.result


def report(result, log):
    leads, mates = result['leads'], result['teammates']
    started = [x for x in leads if x.get('status') == 'started']
    running = [x for x in leads if x.get('status') == 'already running']
    failed = [x for x in leads if x.get('status') not in LIVE]
    resumed = [x for x in mates if x.get('status') == 'resumed']
    mates_running = [x for x in mates if x.get('status') == 'already running']
    mates_failed = [x for x in mates if x.get('status') not in ('resumed', 'already running')]
    lines = [f'{result["windows_opened"]} windows with {result["tabs_opened"]} tabs opened; '
             f'{len(started)} leads started, {len(running)} were already running, {len(failed)} did not start; '
             f'{len(resumed)} teammates resumed, {len(mates_running)} were already running, '
             f'{len(mates_failed)} were not resumed.']
    lines += [f'Lead not started: "{x["title"]}" ({x["session"]}): {x.get("status")}' for x in failed]
    lines += [f'Teammate not resumed: {x["agent_id"]}: {x.get("status")}' for x in mates_failed]
    for x in mates_running:
        if x.get('config') == 'written':
            lines.append(f'Teammate already running, missing from its team config: {x["agent_id"]}: '
                         'its entry and inbox were written again.')
        elif x.get('config') == 'would be written':
            lines.append(f'Teammate already running, missing from its team config: {x["agent_id"]}: '
                         'a restore writes its entry and inbox again.')
        elif x.get('config'):
            lines.append(f'Teammate already running, missing from its team config: {x["agent_id"]}: '
                         f'writing its entry failed, {x["config"]}; its lead\'s messages do not reach it.')
    lines += [f'Swarm {old} now runs on {new}: tmux -L {new} attach' for old, new in sorted(result.get('swarms_now', {}).items())]
    if result['leads_needing_spawn']:
        lines.append("These leads read their team's mail only after they spawn a teammate themselves, "
                     'for example a no-op Haiku teammate:')
        lines += [f'  "{x["title"]}" ({x["team"]})' for x in result['leads_needing_spawn']]
    lines += [f'Note: {note}' for note in result['notes']]
    print('\n'.join(lines), file=log, flush=True)
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('receipt')
    parser.add_argument('--window', type=int, action='append', help='window number in the receipt, from 1')
    parser.add_argument('--session', action='append', help='full uuid of a Claude Code session in the receipt')
    parser.add_argument('--teammates-only', action='store_true',
                        help='resume the teammates without opening tabs, for leads that run already')
    parser.add_argument('--dry-run', action='store_true', help='print the plan; open nothing, start nothing')
    parser.add_argument('--summary', help='write the result as JSON to this file')
    parser.add_argument('--notify', action='store_true', help='show the result as a desktop notification')
    parser.add_argument('--bus-name', default=tr.TERMINAL, help='the terminal server to open tabs in')
    args = parser.parse_args()
    result = Restore(args).run()
    lines = report(result, sys.stdout)
    result.update(finished_at=tr.local_time(time.time()), report=lines)
    if args.summary:
        tr.write_synced(args.summary, result)
    if args.notify and not args.dry_run:
        subprocess.run(['notify-send', '--app-name=Crash resume', 'Crash resume finished', '\n'.join(lines[:12])],
                       stdin=subprocess.DEVNULL, check=False)


if __name__ == '__main__':
    main()
