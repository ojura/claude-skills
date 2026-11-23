"""The live state of GNOME Terminal windows and tabs, the Claude Code sessions in them and
the tmux swarm servers, and the receipt store that keeps that state on disk.

crash-resume-indicator.py records a receipt whenever the state changes, and
restore-receipt.py brings a receipt back.

How a tab is tied to its window and its processes
-------------------------------------------------
gnome-terminal-server gives each tab (a "screen") a uuid and puts
GNOME_TERMINAL_SCREEN=/org/gnome/Terminal/screen/<uuid> into the environment of the
process it starts in the tab, so the tab's first process, and through its session and
controlling terminal every process in the tab, belongs to that screen exactly.

The terminal's GNOME Shell search provider (org.gnome.Shell.SearchProvider2 on the
terminal's bus name) returns every screen uuid for the search term "": it walks
gtk_application_get_windows(), which GTK keeps in most-recently-focused order with new
windows first, and each window's notebook in tab order, and returns the list reversed.
That gives every tab's position, but not where one window's tabs end.

AT-SPI gives each window (a frame) with its tab count, and a window:activate event when a
window gets focus. The daemon reads them through cdp-daemon's atspi_bus.py, which
contacts only the terminal server's application; libatspi would ask every application on
the desktop for its accessibility cache, and GNOME Shell can crash while it answers. GTK
moves a window to the front of its list on the same focus-in, and puts a new window at
the front. TerminalWatch keeps a copy of that order from the events, so splitting the
reversed search list by the tab counts in that order gives each window's tabs, in
notebook order. The windows that existed before the daemon started, and have not had
focus since, are in an order that the daemon has not seen; group_tabs says when that
leaves the split open.
"""
import fcntl
import importlib.machinery
import importlib.util
import itertools
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

HERE = Path(__file__).absolute().parent
sys.path.insert(0, str(HERE.parent.parent / 'cdp-daemon'))
import atspi_bus  # noqa: E402
TERMINAL = 'org.gnome.Terminal'
SCREEN_PREFIX = '/org/gnome/Terminal/screen/'
FORMAT = 1
DBUS_TIMEOUT_MS = 5000
SHELLS = {'zsh', 'bash', 'sh', 'dash', 'fish', 'ksh', 'mksh', 'tcsh', 'csh'}
SWARM_PREFIX = 'claude-swarm-'
TEAM_VARIABLE = 'CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME'
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
RESUME_FLAGS = ('--resume', '-r', '--continue', '-c')


def load_script(path):
    """Import a script by its path, relative to this directory unless absolute. The scripts
    run with python3 -I, which leaves their directory off sys.path, and some have hyphens in
    their names or no .py suffix."""
    path = HERE / path
    name = path.name.replace('-', '_').removesuffix('.py')
    if name in sys.modules:
        return sys.modules[name]
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


inventory = load_script('crash-inventory.py')


def state_dir():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state') / 'crash-resume'


def local_time(epoch):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(epoch))


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return None


# ---------------------------------------------------------------------------------------
# Processes

class Proc:
    __slots__ = ('pid', 'comm', 'ppid', 'pgrp', 'session', 'tty', 'tpgid', 'start', '_argv')

    def __init__(self, pid, comm, fields):
        self.pid, self.comm = pid, comm
        self.ppid, self.pgrp, self.session = int(fields[1]), int(fields[2]), int(fields[3])
        self.tty, self.tpgid, self.start = int(fields[4]), int(fields[5]), fields[19]
        self._argv = None

    @property
    def argv(self):
        if self._argv is None:
            try:
                raw = Path(f'/proc/{self.pid}/cmdline').read_bytes()
            except OSError:
                raw = b''
            self._argv = [a.decode('utf-8', 'replace') for a in raw.split(b'\0')[:-1]]
        return self._argv

    def environ(self, names=None):
        try:
            raw = Path(f'/proc/{self.pid}/environ').read_bytes()
        except OSError:
            return {}
        found = {}
        for item in raw.split(b'\0'):
            key, sep, value = item.partition(b'=')
            if sep:
                key = key.decode('utf-8', 'replace')
                if names is None or key in names:
                    found[key] = value.decode('utf-8', 'replace')
        return found

    def cwd(self):
        try:
            return os.readlink(f'/proc/{self.pid}/cwd')
        except OSError:
            return None


def read_procs():
    procs = {}
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            stat = Path(f'/proc/{entry.name}/stat').read_bytes().decode('utf-8', 'replace')
        except OSError:
            continue
        close = stat.rfind(')')
        procs[int(entry.name)] = Proc(int(entry.name), stat[stat.find('(') + 1:close], stat[close + 2:].split())
    return procs


def tty_name(tty_nr):
    """The device of a controlling-terminal number from /proc/<pid>/stat."""
    major, minor = (tty_nr >> 8) & 0xfff, (tty_nr & 0xff) | ((tty_nr >> 12) & 0xfff00)
    if 136 <= major <= 143:
        return f'/dev/pts/{(major - 136) * 256 + minor}'
    return f'{major}:{minor}' if tty_nr else None


def flag_value(argv, *names):
    for i, arg in enumerate(argv):
        for name in names:
            if arg == name and i + 1 < len(argv):
                return argv[i + 1]
            if arg.startswith(name + '='):
                return arg.split('=', 1)[1]
    return None


def is_shell(argv):
    """An interactive shell: a shell program with options only, so a script it runs, such
    as restore-tab.sh, is a command."""
    return bool(argv) and os.path.basename(argv[0]).lstrip('-') in SHELLS and all(a.startswith('-') for a in argv[1:])


STATUS_MARK = re.compile(r'^[^\w\s"\'(\[]+\s+')


def plain_title(title):
    """A tab title without the status mark Claude Code puts in front of it (a spinner while
    it works, a star when it waits), for labels; titles never identify a tab."""
    return STATUS_MARK.sub('', title or '').strip()


def swarm_socket(argv):
    """The socket of a tmux client attached to a swarm server, or None."""
    name = flag_value(argv, '-L')
    if (argv and os.path.basename(argv[0]) == 'tmux' and name and name.startswith(SWARM_PREFIX)
            and set(argv) & {'attach', 'a', 'attach-session'}):
        return name
    return None


def command_text(argvs):
    return ' | '.join(shlex.join(argv) for argv in argvs)


# ---------------------------------------------------------------------------------------
# Splitting the tab order into windows

def group_tabs(order, frames, mru, known, prior):
    """Split the search provider's tab order into windows.

    order   screen uuids: windows in GTK's most-recently-focused order, each window's tabs
            in notebook order (the search provider's list reversed)
    frames  {frame path: tab count} from AT-SPI
    mru     frame paths, the daemon's copy of GTK's window order
    known   how many leading entries of mru are in GTK's order for certain: those that got
            focus or appeared while the daemon watched
    prior   {screen uuid: window key} from the previous receipt of the same terminal server

    Returns (windows, how), windows being [(frame path, [screen uuids], known)] in window
    order, or None when the counts do not add up to the order (a tab opened or closed
    between the two reads). how is "exact" when the split follows from the known order,
    "previous receipt" when the windows of unknown order have only one split that agrees with
    every pair of neighbouring tabs the previous receipt knew the windows of, and "not
    determinable" otherwise. known says whether a window's tabs are certain: they are for
    every window unless how is "not determinable", and then only for the windows in the
    known order. Only known windows are evidence for the next receipt, so a guess does not
    turn into evidence.
    """
    if sum(frames.values()) != len(order):
        return None
    fixed = [f for f in mru[:known] if f in frames]
    rest = [f for f in frames if f not in fixed]
    rest.sort(key=lambda f: mru.index(f) if f in mru else len(mru))

    def split(frame_order, certain):
        windows, at = [], 0
        for f in frame_order:
            windows.append((f, order[at:at + frames[f]], certain or f in fixed))
            at += frames[f]
        return windows

    if len(rest) <= 1 or len({frames[f] for f in rest}) == 1:
        # One window of unknown order, or several with the same tab count: every order of
        # them splits the tail at the same places.
        return split(fixed + rest, True), 'exact'
    if len(rest) > 7:
        return split(fixed + rest, False), 'not determinable'

    def boundaries(windows):
        cuts, at = set(), 0
        for _, screens, _ in windows[:-1]:
            at += len(screens)
            cuts.add(at)
        return cuts

    evidence = {}
    for i in range(1, len(order)):
        a, b = prior.get(order[i - 1]), prior.get(order[i])
        if a is not None and b is not None:
            evidence[i] = a != b  # True: the previous receipt had a window boundary here
    scored = []
    for perm in itertools.permutations(rest):
        windows = split(fixed + list(perm), True)
        cuts = boundaries(windows)
        disagreements = sum(1 for i, cut in evidence.items() if (i in cuts) != cut)
        scored.append((disagreements, windows, cuts))
    best = min(s[0] for s in scored)
    best_cuts = {frozenset(s[2]) for s in scored if s[0] == best}
    windows = next(s[1] for s in scored if s[0] == best)
    if best == 0 and len(best_cuts) == 1 and evidence:
        return windows, 'previous receipt'
    return [(f, screens, f in fixed) for f, screens, _ in windows], 'not determinable'


# ---------------------------------------------------------------------------------------
# The terminal server

class TerminalWatch:
    """What a gnome-terminal-server shows: its windows, their tabs, and the windows' focus
    order as far as the daemon has seen it. Call on_activate for each AT-SPI
    window:activate event; snapshot() reads the rest."""

    def __init__(self, bus, bus_name=TERMINAL):
        self.bus, self.bus_name = bus, bus_name
        self.server = None  # (pid, start ticks)
        self.mru, self.known = [], 0
        self.prior = {}
        self.observed = False
        self.app = None  # the server's bus name on the accessibility bus
        self.leaders = {}  # (pid, start) of a tab's first process -> screen uuid

    def _call(self, path, interface, method, args, reply):
        return self.bus.call_sync(self.bus_name, path, interface, method, args,
                                  GLib.VariantType(reply) if reply else None,
                                  Gio.DBusCallFlags.NO_AUTO_START, DBUS_TIMEOUT_MS, None).unpack()

    def server_identity(self):
        """(pid, start ticks) of the process that owns the terminal's bus name, or None. A
        restart of the server, including a crash and a new start, gives a new identity."""
        try:
            owner = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                       'GetNameOwner', GLib.Variant('(s)', (self.bus_name,)),
                                       GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, DBUS_TIMEOUT_MS,
                                       None).unpack()[0]
            pid = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                     'GetConnectionUnixProcessID', GLib.Variant('(s)', (owner,)),
                                     GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, DBUS_TIMEOUT_MS,
                                     None).unpack()[0]
        except GLib.Error:
            return None
        start = inventory.process_start(pid)
        return (pid, start) if start else None

    def set_server(self, identity, prior_windows=None):
        """Start watching a server instance. prior_windows are the windows of this server's
        previous receipt: their frames seed the order, without being trusted as known, and
        the windows the receipt knew the tabs of are evidence for the split."""
        self.server, self.app, self.leaders = identity, None, {}
        self.mru, self.known, self.prior, self.observed = [], 0, {}, False
        for index, window in enumerate(prior_windows or ()):
            if window.get('frame'):
                self.mru.append(window['frame'])
            if window.get('known'):
                for tab in window['tabs']:
                    self.prior[tab['screen']] = window.get('frame') or index

    def on_activate(self, frame):
        if frame in self.mru:
            index = self.mru.index(frame)
            self.mru.pop(index)
            if index >= self.known:
                self.known += 1
        else:
            self.known += 1
        self.mru.insert(0, frame)

    def screen_order(self):
        """Screen uuids, windows in GTK's focus order and tabs in notebook order, with titles."""
        ids = self._call('/org/gnome/Terminal/SearchProvider', 'org.gnome.Shell.SearchProvider2',
                         'GetInitialResultSet', GLib.Variant('(as)', ([''],)), '(as)')[0]
        metas = self._call('/org/gnome/Terminal/SearchProvider', 'org.gnome.Shell.SearchProvider2',
                           'GetResultMetas', GLib.Variant('(as)', (ids,)), '(aa{sv})')[0] if ids else []
        return list(reversed(ids)), {m['id']: m.get('name', '') for m in metas}

    def _application(self):
        """The terminal server's accessibility root, a new Node each time so its windows are
        read again. Only the registry and the bus daemon are asked which application the
        server registered."""
        pid = self.server[0]
        try:
            if self.app is not None and atspi_bus.owner_pid(self.app) == pid:
                return atspi_bus.Node(self.app, atspi_bus.ROOT_PATH)
        except GLib.Error:
            pass
        node = atspi_bus.application_of(pid)
        self.app = node.bus_name if node else None
        return node

    @staticmethod
    def _tab_list(node, depth=0):
        role = node.get_role_name()
        if role == 'page tab list':
            return node
        if depth >= 4 or role in ('menu bar', 'menu'):
            return None
        for i in range(node.get_child_count()):
            child = node.get_child_at_index(i)
            found = child is not None and TerminalWatch._tab_list(child, depth + 1)
            if found:
                return found
        return None

    def frames(self):
        """{frame path: {"count", "active", "selected"}} for the server's terminal windows, in
        AT-SPI order, or None when AT-SPI does not list the server."""
        app = self._application()
        if app is None:
            return None
        found = {}
        for i in range(app.get_child_count()):
            frame = app.get_child_at_index(i)
            if frame is None or frame.get_role_name() != 'frame':
                continue
            tabs = self._tab_list(frame)
            if tabs is None:
                continue
            selected = None
            try:
                child = tabs.get_selected_child(0)
                selected = child.get_index_in_parent() if child is not None else None
            except GLib.Error:
                pass
            found[frame.path] = {'count': tabs.get_child_count(), 'selected': selected,
                                 'active': frame.has_state(atspi_bus.STATE_ACTIVE)}
        return found

    def _note_frames(self, frames):
        """Keep the focus order in step with the frames AT-SPI lists now: a frame that is
        gone leaves, a new frame goes in front (GTK puts a new window first), and the frame
        with focus goes first. The frames found at the first look at a server existed before
        the daemon watched it, so they go to the back, in an order the daemon does not know."""
        for gone in [f for f in self.mru if f not in frames]:
            index = self.mru.index(gone)
            self.mru.pop(index)
            if index < self.known:
                self.known -= 1
        for frame in frames:
            if frame not in self.mru:
                if self.observed:
                    self.on_activate(frame)
                else:
                    self.mru.append(frame)
        self.observed = True
        for frame, info in frames.items():
            if info['active'] and self.mru[0] != frame:
                self.on_activate(frame)

    def windows(self):
        """Read the windows and their tabs: (windows, how, titles), where windows is a list of
        {"frame", "screens", "selected"} in focus order. Reads AT-SPI before and after the
        search provider and gives up (returns None) when a window or tab count changed
        in between."""
        for _ in range(3):
            before = self.frames()
            order, titles = self.screen_order()
            after = self.frames()
            if before != after:
                continue
            if after is None:
                return [{'frame': None, 'screens': order, 'selected': None, 'known': False}], 'not determinable', titles
            self._note_frames(after)
            grouped = group_tabs(order, {f: v['count'] for f, v in after.items()}, self.mru, self.known, self.prior)
            if grouped is None:
                continue
            windows, how = grouped
            return [{'frame': f, 'screens': s, 'selected': after[f]['selected'], 'known': k}
                    for f, s, k in windows], how, titles
        return None


# ---------------------------------------------------------------------------------------
# Tabs and swarms

def claude_facts(proc, registry):
    """What a Claude Code process needs for its restore: its session, team and proxy."""
    argv = proc.argv
    entry = registry.get(proc.pid) or {}
    env = proc.environ({TEAM_VARIABLE, 'ANTHROPIC_BASE_URL'})
    resume = flag_value(argv, '--resume', '-r')
    session = entry.get('sessionId') or (resume if resume and UUID.fullmatch(resume) else None)
    resumed = any(a in RESUME_FLAGS or a.startswith('--resume=') for a in argv[1:])
    team, team_source = env.get(TEAM_VARIABLE), TEAM_VARIABLE
    agent_id = flag_value(argv, '--agent-id') or ''
    if not team and agent_id.startswith('team-lead@'):
        team, team_source = agent_id.split('@', 1)[1], 'the team-lead identity on its command line'
    if not team and session and not resumed:
        team, team_source = 'session-' + session[:8], 'the implicit team of a new session'
    elif not team:
        team_source = (f'not determinable from the process: it resumed a session without {TEAM_VARIABLE}, '
                       f'so Claude Code gave it a new random team name')
    return {
        'pid': proc.pid, 'argv': argv, 'session': session, 'team': team, 'team_source': team_source,
        'base_url': env.get('ANTHROPIC_BASE_URL'), 'proxy': bool(env.get('ANTHROPIC_BASE_URL')),
        'agent_id': flag_value(argv, '--agent-id'), 'cwd': proc.cwd(), 'registry_cwd': entry.get('cwd'),
        'name': entry.get('name'), 'print_mode': '-p' in argv or '--print' in argv,
    }


def describe_tab(screen, leader, procs, by_session, registry):
    tab = {'screen': screen, 'pid': None, 'pty': None, 'cwd': None, 'kind': 'exited'}
    if leader is None:
        return tab  # the tab's process ended and the profile keeps the tab open
    tab.update(pid=leader.pid, pty=tty_name(leader.tty), cwd=leader.cwd(), kind='shell')
    members = by_session.get(leader.pid, [])
    claudes = [p for p in members if inventory.is_claude(p.pid, p.argv)]
    top = []
    for p in claudes:
        parent, nested = procs.get(p.ppid), False
        while parent is not None and parent.pid != leader.pid and parent.session == leader.pid:
            if parent in claudes:
                nested = True
                break
            parent = procs.get(parent.ppid)
        if not nested:
            top.append(p)
    top.sort(key=lambda p: (p.pgrp != leader.tpgid, p.pid))
    facts = claude_facts(top[0], registry) if top else None
    if facts and not facts['print_mode']:
        tab['kind'], tab['claude'] = 'claude', facts
        return tab
    attach = next((p for p in members if swarm_socket(p.argv)), None)
    if attach is not None:
        tab['kind'], tab['swarm'] = 'swarm-attach', {'socket': swarm_socket(attach.argv)}
        return tab
    if len(leader.argv) >= 4 and os.path.basename(leader.argv[1]) == 'swarm-attach.sh':
        # still waiting for its restore to name the server; the last argument is the old one
        tab['kind'], tab['swarm'] = 'swarm-attach', {'socket': leader.argv[-1]}
        return tab
    job = []
    if leader.tpgid > 0 and leader.tpgid != leader.pgrp:
        # A foreground job of the shell: the shell's children in the terminal's foreground
        # process group, more than one for a pipeline.
        job = [p for p in members if p.pgrp == leader.tpgid and p.ppid == leader.pid] or \
              [p for p in members if p.pid == leader.tpgid]
        job.sort(key=lambda p: p.pid)
    elif not is_shell(leader.argv):
        job = [leader]  # the tab was opened to run this program
    if job:
        tab['kind'] = 'command'
        tab['command'] = {'argv': [p.argv for p in job], 'text': command_text([p.argv for p in job]),
                          'cwd': job[0].cwd()}
    return tab


def swarm_dir():
    return Path(os.environ.get('TMUX_TMPDIR') or '/tmp') / f'tmux-{os.getuid()}'


def tmux(name, *args):
    """Output of a tmux command on the server with this socket name, or None when it fails,
    as it does when the server does not run."""
    try:
        out = subprocess.run(['tmux', '-L', name, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def swarm_socket_name(argv):
    """The swarm socket a tmux command line names with -L, or with -S in the swarm directory."""
    name = flag_value(argv, '-L')
    if not name:
        sock = flag_value(argv, '-S')
        name = Path(sock).name if sock and Path(sock).parent == swarm_dir() else None
    return name if name and name.startswith(SWARM_PREFIX) else None


class SwarmWatch:
    """The tmux swarm servers and the agent in each pane. tmux is asked again only when the
    server processes or their pane processes changed."""

    def __init__(self):
        self.cache = {}  # socket -> (signature, swarm)

    def swarms(self, procs):
        servers = {}
        for p in procs.values():
            if p.argv and os.path.basename(p.argv[0]) == 'tmux' and p.session == p.pid:
                name = swarm_socket_name(p.argv)
                if name:
                    servers[name] = p
        children = {}
        for p in procs.values():
            children.setdefault(p.ppid, []).append(p)
        found = []
        for path in sorted(swarm_dir().glob(SWARM_PREFIX + '*')):
            name = path.name
            server = servers.get(name)
            signature = None
            if server is not None:
                signature = (server.pid, server.start, tuple(sorted((c.pid, c.start) for c in children.get(server.pid, ()))))
                cached = self.cache.get(name)
                if cached and cached[0] == signature:
                    found.append(cached[1])
                    continue
            panes_out = tmux(name, 'list-panes', '-a', '-F', '\t'.join((
                '#{session_name}', '#{window_index}', '#{pane_index}', '#{pane_id}', '#{pane_pid}', '#{pane_current_path}')))
            if panes_out is None:
                continue  # a socket left behind by a server that ended
            layouts = tmux(name, 'list-windows', '-a', '-F', '#{session_name}\t#{window_index}\t#{window_layout}') or ''
            panes = []
            for line in panes_out.splitlines():
                session, window, index, pane_id, pid, cwd = line.split('\t', 5)
                proc = procs.get(int(pid))
                argv = proc.argv if proc else []
                env = proc.environ({TEAM_VARIABLE, 'ANTHROPIC_BASE_URL'}) if proc else {}
                resume = flag_value(argv, '--resume')
                panes.append({
                    'session': session, 'window': int(window), 'index': int(index), 'pane': pane_id,
                    'pid': int(pid), 'cwd': cwd, 'argv': argv,
                    'agent_id': flag_value(argv, '--agent-id') if proc and inventory.is_claude(proc.pid, argv) else None,
                    'team': flag_value(argv, '--team-name'),
                    'transcript': resume if resume and UUID.fullmatch(resume) else None,
                    'model': flag_value(argv, '--model'), 'effort': flag_value(argv, '--effort'),
                    'proxy': bool(env.get('ANTHROPIC_BASE_URL')), 'base_url': env.get('ANTHROPIC_BASE_URL'),
                })
            swarm = {'socket': name, 'server_pid': server.pid if server else None,
                     'layouts': [dict(zip(('session', 'window', 'layout'), line.split('\t', 2)))
                                 for line in layouts.splitlines()],
                     'panes': panes}
            if signature is not None:
                self.cache[name] = (signature, swarm)
            found.append(swarm)
        return found


# ---------------------------------------------------------------------------------------
# A whole receipt

def tab_leaders(server_pid, procs, cache):
    """{screen uuid: the tab's first process}, from GNOME_TERMINAL_SCREEN in the environment
    of each process the terminal server started."""
    leaders, keep = {}, {}
    for p in procs.values():
        if p.ppid != server_pid:
            continue
        key = (p.pid, p.start)
        screen = cache.get(key)
        if screen is None:
            value = p.environ({'GNOME_TERMINAL_SCREEN'}).get('GNOME_TERMINAL_SCREEN', '')
            # The object path spells the screen's uuid with underscores for its dashes.
            screen = value[len(SCREEN_PREFIX):].replace('_', '-') if value.startswith(SCREEN_PREFIX) else ''
        keep[key] = screen
        if screen:
            leaders[screen] = p
    cache.clear()
    cache.update(keep)
    return leaders


def snapshot(watch, swarms):
    """Read the live state into a receipt dict, or return None when the terminal server did
    not answer consistently (try again on the next scan)."""
    now = time.time()
    identity = watch.server_identity()
    if identity != watch.server:
        watch.set_server(identity)
    procs = read_procs()
    receipt = {'format': FORMAT, 'taken_epoch': now, 'taken_at': local_time(now), 'host': socket.gethostname(),
               'boot_id': boot_id(), 'terminal': {'bus_name': watch.bus_name, 'running': identity is not None},
               'windows': [], 'swarms': swarms.swarms(procs)}
    receipt['swarms'] += PendingTeammates().swarms(receipt['swarms'])
    if identity is None:
        return receipt
    try:
        read = watch.windows()
    except GLib.Error:
        return None
    if read is None:
        return None
    windows, how, titles = read
    receipt['terminal'].update(pid=identity[0], start=identity[1], grouping=how)
    registry = inventory.live_registry()
    leaders = tab_leaders(identity[0], procs, watch.leaders)
    by_session = {}
    for p in procs.values():
        by_session.setdefault(p.session, []).append(p)
    for window in windows:
        tabs = []
        for screen in window['screens']:
            tab = describe_tab(screen, leaders.get(screen), procs, by_session, registry)
            tab['title'] = titles.get(screen, '')
            tabs.append(tab)
        receipt['windows'].append({'frame': window['frame'], 'selected': window['selected'],
                                   'known': window['known'], 'tabs': tabs})
    return receipt


def same_server(a, b):
    ta, tb = (a or {}).get('terminal', {}), (b or {}).get('terminal', {})
    return (a or {}).get('boot_id') == (b or {}).get('boot_id') and ta.get('pid') == tb.get('pid') \
        and ta.get('start') == tb.get('start')


def signature(receipt):
    """The parts of a receipt a restore uses, for telling whether the state changed: tab
    titles, the selected tab and the window order change all the time and are refreshed
    with the next write."""
    terminal = receipt.get('terminal', {})
    windows = []
    for window in receipt.get('windows', ()):
        tabs = []
        for tab in window['tabs']:
            claude = tab.get('claude') or {}
            tabs.append((tab['screen'], tab['kind'], tab.get('cwd'), claude.get('session'), claude.get('team'),
                         claude.get('proxy'), claude.get('pid'), (tab.get('command') or {}).get('text'),
                         (tab.get('swarm') or {}).get('socket')))
        windows.append(tuple(tabs))
    swarms = tuple(sorted((s['socket'], tuple((p['pane'], p['pid'], p['agent_id']) for p in s['panes']))
                          for s in receipt.get('swarms', ())))
    return (terminal.get('pid'), terminal.get('start'), terminal.get('grouping'), frozenset(windows), swarms)


def contents(receipt):
    """Screens, Claude sessions and swarm panes in a receipt, for telling what went away."""
    screens, sessions, panes = set(), set(), set()
    for window in receipt.get('windows', ()):
        for tab in window['tabs']:
            screens.add(tab['screen'])
            if tab.get('claude', {}).get('session'):
                sessions.add(tab['claude']['session'])
    for swarm in receipt.get('swarms', ()):
        for pane in swarm['panes']:
            panes.add((swarm['socket'], pane['pane'], pane['pid']))
    return screens, sessions, panes


def lost(old, new):
    """Whether anything in old is missing from new."""
    return any(a - b for a, b in zip(contents(old), contents(new)))


def everything_ended(old, new):
    """Why every tab, or every Claude Code session, of old is gone from new, or None. Closing
    the last terminal window does this while the terminal server may keep running, and so
    can a logout or a shutdown that ends the tabs before the server."""
    old_screens, old_sessions, _ = contents(old)
    new_screens, new_sessions, _ = contents(new)
    if old_screens and not old_screens & new_screens:
        return 'every tab closed while the terminal server ran'
    if old_sessions and not old_sessions & new_sessions:
        return 'every Claude Code session ended while the terminal server ran'
    return None


def summary(receipt):
    tabs = [t for w in receipt.get('windows', ()) for t in w['tabs']]
    claude = sum(1 for t in tabs if t['kind'] == 'claude')
    teammates = sum(1 for s in receipt.get('swarms', ()) for p in s['panes'] if p.get('agent_id'))
    return {'windows': len(receipt.get('windows', ())), 'tabs': len(tabs), 'claude': claude, 'teammates': teammates}


def has_work(receipt):
    s = summary(receipt or {})
    return bool(s['tabs'] or s['teammates'])


def running_now(current):
    """The Claude Code sessions and teammates that run now, from the daemon's current receipt.
    Its swarm entries for teammates a restore is still bringing back do not run."""
    current = current or {}
    sessions = {t['claude']['session'] for w in current.get('windows', ()) for t in w['tabs']
                if t['kind'] == 'claude' and (t.get('claude') or {}).get('session')}
    teammates = {p['agent_id'] for s in current.get('swarms', ()) if not s.get('pending_from')
                 for p in s['panes'] if p.get('agent_id')}
    return sessions, teammates


def not_running(receipt, current):
    """What of receipt does not run now: its Claude Code sessions that have a message from the
    user in their transcript and that the current receipt does not list, and its teammates
    that the current receipt does not list as running, with the totals of both."""
    sessions, teammates = running_now(current)
    receipt_sessions = [t['claude']['session'] for w in receipt.get('windows', ()) for t in w['tabs']
                        if t['kind'] == 'claude' and (t.get('claude') or {}).get('session')]
    receipt_teammates = {p['agent_id'] for s in receipt.get('swarms', ()) for p in s['panes'] if p.get('agent_id')}
    return {'sessions': sum(1 for u in receipt_sessions if u not in sessions and inventory.has_user_message(u)),
            'sessions_total': len(receipt_sessions),
            'teammates': len(receipt_teammates - teammates), 'teammates_total': len(receipt_teammates)}


# ---------------------------------------------------------------------------------------
# The store

def write_synced(path, data):
    """Write JSON so that after a power loss the file holds either the old or the new
    content: a temporary file in the same directory, synced, renamed over the target, and
    the directory synced so the rename itself is on disk."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
        fh.write('\n')
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class PendingTeammates:
    """The teammates restore-receipt.py is bringing back: agent id -> the receipt that records
    it. restore-receipt.py adds its teammates before it opens a tab. Each receipt the daemon
    writes then lists those of them that do not run, as recorded in their own receipt, so a
    restore that a crash cuts short, or a teammate that did not come back, leaves them in the
    next receipt instead of a receipt without them. An entry ends when its teammate runs
    again, or when its receipt is deleted."""

    def __init__(self, path=None):
        self.path = Path(path) if path else state_dir() / 'pending-teammates.json'

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def edit(self, change):
        """Apply change to the entries under a lock, since the daemon and a restore both write."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + '.lock'), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = self.read()
            new = change(dict(entries))
            if new != entries:
                if new:
                    write_synced(self.path, new)
                else:
                    self.path.unlink(missing_ok=True)
            return new

    def add(self, receipt_path, agent_ids):
        source = str(Path(receipt_path).absolute())
        return self.edit(lambda entries: {**entries, **{a: source for a in agent_ids}})

    def remove(self, agent_ids):
        drop = set(agent_ids)
        return self.edit(lambda entries: {a: p for a, p in entries.items() if a not in drop})

    def swarms(self, live_swarms):
        """Swarm entries, as their receipts record them, for the pending teammates that do
        not run in live_swarms. Entries of teammates that run, or that their receipt does not
        list, end here."""
        entries = self.read()
        if not entries:
            return []
        live = {p.get('agent_id') for s in live_swarms for p in s['panes'] if p.get('agent_id')}
        receipts, found, done = {}, {}, set()
        for agent_id, source in entries.items():
            if agent_id in live:
                done.add(agent_id)
                continue
            if source not in receipts:
                try:
                    receipts[source] = json.loads(Path(source).read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    receipts[source] = None
            recorded = receipts[source] or {}
            match = next(((s, p) for s in recorded.get('swarms', ()) for p in s['panes']
                          if p.get('agent_id') == agent_id), None)
            if match is None:
                done.add(agent_id)
                continue
            swarm, pane = match
            entry = found.setdefault((source, swarm['socket']), {
                'socket': swarm['socket'], 'server_pid': None, 'layouts': swarm.get('layouts', []),
                'panes': [], 'pending_from': source})
            entry['panes'].append(pane)
        if done:
            self.remove(done)
        return list(found.values())


class ReceiptStore:
    """current.json holds the live receipt. When the terminal server it describes ends, when
    every tab or every Claude Code session in it ends while the server still runs, or when
    the daemon starts and finds a receipt of a server that no longer runs (after a reboot, a
    new login, or a crash that took the daemon down too), that receipt moves to archive/ as
    a resumable entry before anything is written over it. The newest KEEP archived
    receipts are kept, which covers weeks at a few crashes a week. saves/ holds the
    snapshots the user saves from the menu, like save slots; they stay until the user
    deletes them."""

    KEEP = 30

    def __init__(self, root=None):
        self.root = Path(root) if root else state_dir() / 'receipts'
        self.current = self.root / 'current.json'
        self.archive_dir = self.root / 'archive'
        self.saves_dir = self.root / 'saves'

    def read(self, path=None):
        try:
            return json.loads(Path(path or self.current).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    def write_current(self, receipt):
        write_synced(self.current, receipt)

    def archive(self, receipt, reason, at=None):
        at = at or time.time()
        for path, kept in self.archives():
            if kept.get('taken_epoch') == receipt.get('taken_epoch') and same_server(kept, receipt):
                return path  # already archived, for example before a power loss cut the next write
        entry = dict(receipt, archived_epoch=at, archived_at=local_time(at), archive_reason=reason)
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(receipt.get('taken_epoch', at)))
        path = self.archive_dir / f'{stamp}-{re.sub(r"[^a-z0-9]+", "-", reason.lower()).strip("-")}.json'
        write_synced(path, entry)
        for old, _ in self.archives()[self.KEEP:]:
            old.unlink(missing_ok=True)
        return path

    def archives(self):
        """[(path, receipt)], newest first."""
        found = []
        for path in self.archive_dir.glob('*.json'):
            receipt = self.read(path)
            if receipt:
                found.append((path, receipt))
        found.sort(key=lambda item: item[1].get('taken_epoch', 0), reverse=True)
        return found

    def save(self, receipt, at=None):
        """Keep receipt in saves/ as a save slot; return its path."""
        at = at or time.time()
        entry = dict(receipt, saved_epoch=at, saved_at=local_time(at))
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(at))
        path, n = self.saves_dir / f'{stamp}-saved.json', 1
        while path.exists():  # two saves within one second
            n += 1
            path = self.saves_dir / f'{stamp}-saved-{n}.json'
        write_synced(path, entry)
        return path

    def saves(self):
        """[(path, receipt)] of the save slots, newest first."""
        found = []
        for path in self.saves_dir.glob('*.json'):
            receipt = self.read(path)
            if receipt:
                found.append((path, receipt))
        found.sort(key=lambda item: item[1].get('saved_epoch', 0), reverse=True)
        return found

    def delete_save(self, path):
        path = Path(path)
        if path.parent != self.saves_dir:
            raise ValueError(f'{path} is not a save slot')
        path.unlink(missing_ok=True)
