#!/usr/bin/env python3
"""Keep a resume receipt of the GNOME Terminal windows and tabs, the Claude Code sessions
in them and the tmux swarms, and offer it from an indicator in the top bar.

usage: crash-resume-indicator.py [--interval SECONDS] [--no-indicator] [--bus-name NAME]
                                 [--state-dir DIR]
       crash-resume-indicator.py --print

The receipt is ~/.local/state/crash-resume/receipts/current.json. It is written whenever
the state a restore uses changes, atomically and synced to disk, so a power loss leaves the
last state before it. A receipt describes one run of gnome-terminal-server. When that
server ends while the daemon runs (every tab vanishes at once when it crashes), when every
tab or every Claude Code session ends while the server still runs (the last window closed),
or when the daemon starts and finds a receipt of a server that no longer runs (after a
reboot, a logout and new login, or a GNOME Shell crash), the receipt moves to
receipts/archive/ before anything is written over it, and the indicator's menu offers to
resume it: everything, a window, or one Claude Code session. restore-receipt.py does the restore.
The menu offers the newest archived receipt that holds something not running now: a teammate,
or a Claude Code session with a reply from a model in its transcript. The others are in a
submenu, each with how many of its sessions and teammates do not run.

"Save a snapshot now" in the menu scans the terminals and keeps the result in
receipts/saves/ as a save slot, which stays until the user deletes it from the menu. The
"Saved snapshots" submenu offers each slot's resume items as for an archived receipt.

A scan that finds tabs, sessions or swarm panes gone is written only when the next scan
finds the same terminal server still running: a crash in progress takes tabs away before
the server ends, and waiting one scan keeps the receipt from before it. The daemon stops
without writing when it is told to stop, as it is when the login session ends.

--print prints the receipt a scan reads now. --no-indicator runs without the top-bar icon,
--bus-name watches another terminal server (a test instance started with --app-id) and
--state-dir keeps the receipts elsewhere; the tests use these.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).absolute().parent
sys.path.insert(0, str(HERE))
import terminal_receipt as tr  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402

RESTORE = HERE / 'restore-receipt.py'
# Tab titles change while Claude Code works; on their own they refresh the receipt this often.
TITLE_REFRESH = 300


def log(message):
    print(f'{time.strftime("%H:%M:%S")} {message}', file=sys.stderr, flush=True)


def titles(receipt):
    return [t.get('title') for w in receipt.get('windows', ()) for t in w['tabs']]


class Recorder:
    """Scans the live state and keeps the receipt store current."""

    def __init__(self, bus, bus_name, store):
        self.store = store
        self.watch = tr.TerminalWatch(bus, bus_name)
        self.swarms = tr.SwarmWatch()
        self.last = None
        self.last_write = 0
        self.loss_seen = False
        self.stopping = False
        self.changed = []  # callbacks after a write or an archive
        self.senders = {}  # accessibility bus name -> process id

    def start(self):
        current = self.store.read()
        identity = self.watch.server_identity()
        live_terminal = {'boot_id': tr.boot_id(), 'terminal': {'pid': identity[0], 'start': identity[1]}
                         if identity else {}}
        if current and tr.has_work(current) and not tr.same_server(current, live_terminal):
            path = self.store.archive(current, 'the daemon started and its terminal server no longer ran')
            log(f'the receipt of a terminal server that no longer runs went to {path}')
        elif current:
            self.last = current
            self.watch.set_server(identity, current.get('windows'))

    def on_activate(self, sender, path):
        """A window:activate event from sender, an application's bus name. Only the bus
        daemon is asked which process sent it, so the other applications are not contacted."""
        try:
            if self.watch.server and self.sender_pid(sender) == self.watch.server[0]:
                self.watch.on_activate(path)
        except GLib.Error:
            pass

    def sender_pid(self, sender):
        if sender not in self.senders:  # a unique bus name is never given to another connection
            self.senders[sender] = tr.atspi_bus.owner_pid(sender)
        return self.senders[sender]

    def scan(self):
        if self.stopping:
            return
        receipt = tr.snapshot(self.watch, self.swarms)
        if receipt is None or self.stopping:
            return  # the terminal server answered inconsistently; the next scan reads again
        last = self.last
        if last and tr.has_work(last) and last['terminal'].get('running') and not tr.same_server(last, receipt):
            path = self.store.archive(last, 'the terminal server ended')
            log(f'terminal server {last["terminal"].get("pid")} ended; its receipt went to {path}')
            self.loss_seen = False
            self.write(receipt)
            return
        if last and tr.lost(last, receipt) and not self.loss_seen:
            self.loss_seen = True  # written by the next scan if the server still runs then
            return
        self.loss_seen = False
        reason = last and tr.everything_ended(last, receipt)
        if reason:
            path = self.store.archive(last, reason)
            log(f'{reason}; the receipt from before went to {path}')
        if (last is None or tr.signature(last) != tr.signature(receipt)
                or (titles(last) != titles(receipt) and time.time() - self.last_write > TITLE_REFRESH)):
            self.write(receipt)

    def write(self, receipt):
        self.store.write_current(receipt)
        self.last, self.last_write = receipt, time.time()
        for callback in self.changed:
            callback()

    def save_now(self):
        """Save what is open now as a save slot. Return (path, receipt, fresh), where fresh
        is False when the scan did not read consistently and the newest receipt, at most one
        scan old, was saved instead; return None when no tab or teammate is open."""
        receipt, fresh = tr.snapshot(self.watch, self.swarms), True
        if receipt is None:
            receipt, fresh = self.last, False
        if not tr.has_work(receipt):
            return None
        return self.store.save(receipt), receipt, fresh


class Indicator:
    """The top-bar icon and its menu, through the AppIndicator extension."""

    def __init__(self, recorder, args):
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('AppIndicator3', '0.1')
        from gi.repository import AppIndicator3, Gtk
        self.Gtk = Gtk
        self.recorder, self.args = recorder, args
        self.restore = None  # (Popen, log path, summary path, started)
        self.last_restore = None
        self.indicator = AppIndicator3.Indicator.new('crash-resume', 'document-revert-symbolic',
                                                     AppIndicator3.IndicatorCategory.APPLICATION_STATUS)
        self.indicator.set_title('Crash resume')
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self.header = None
        self.state = None  # what the menu shows of the archive and the save slots; see menu_state
        recorder.changed.append(self.refresh)
        self.build()

    def item(self, menu, label, callback=None, sensitive=True):
        item = self.Gtk.MenuItem(label=label)
        item.set_sensitive(sensitive)
        if callback:
            item.connect('activate', lambda _item: callback())
        menu.append(item)
        return item

    def header_text(self):
        last = self.recorder.last
        if not last:
            return 'No receipt written yet'
        s = tr.summary(last)
        text = (f'Receipt taken {last["taken_at"][11:]}: {s["windows"]} windows, {s["tabs"]} tabs, '
                f'{s["claude"]} Claude sessions, {s["teammates"]} teammates')
        if last.get('terminal', {}).get('grouping') == 'not determinable':
            text += ' (window grouping not determinable yet)'
        return text

    def menu_state(self):
        """The archived receipts with what of each does not run now, and the save slots. The
        menu is built again when this changes, as when a restored session starts."""
        store = self.recorder.store
        running = tr.inventory.running_sessions()
        archives = [(path, receipt, tr.not_running(receipt, running)) for path, receipt in store.archives()]
        saves = store.saves()
        key = (tuple((str(path), tuple(sorted(m.items()))) for path, _, m in archives), tuple(str(p) for p, _ in saves))
        return archives, saves, key

    def refresh(self):
        state = self.menu_state()
        if state[2] != self.state:
            self.build(state)
        elif self.header is not None:
            self.header.set_label(self.header_text())

    @staticmethod
    def missing_text(m):
        if m['sessions'] or m['teammates']:
            return (f'{m["sessions"]} of {m["sessions_total"]} Claude sessions and {m["teammates"]} of '
                    f'{m["teammates_total"]} teammates not running')
        if m['sessions_total'] or m['teammates_total']:
            return 'nothing in it needs resuming now'
        return 'no Claude sessions or teammates'

    def kept_label(self, receipt, m):
        return f'From {receipt["taken_at"]}, kept when {receipt.get("archive_reason")}: {self.missing_text(m)}'

    @staticmethod
    def counts_text(receipt):
        s = tr.summary(receipt)
        return f'{s["windows"]} windows, {s["tabs"]} tabs, {s["claude"]} Claude sessions, {s["teammates"]} teammates'

    @staticmethod
    def notify(title, body):
        subprocess.Popen(['notify-send', '--app-name=Crash resume', title, body], stdin=subprocess.DEVNULL,
                         start_new_session=True)

    def save_snapshot(self):
        try:
            saved = self.recorder.save_now()
        except Exception:  # noqa: BLE001 - a failed save is reported, and the daemon keeps running
            log('saving a snapshot failed:\n' + traceback.format_exc())
            self.notify('Snapshot not saved', 'Reading the terminals failed; the daemon log has the error.')
            return
        if saved is None:
            self.notify('Snapshot not saved', 'No terminal tab or tmux teammate is open.')
            return
        path, receipt, fresh = saved
        log(f'snapshot saved to {path}')
        body = self.counts_text(receipt)
        if not fresh:
            body += f'\nThe terminals did not answer consistently, so this is the receipt taken {receipt["taken_at"][11:]}.'
        self.notify('Snapshot saved', body)
        self.build()

    def delete_snapshot(self, path):
        self.recorder.store.delete_save(path)
        log(f'snapshot {path} deleted')
        self.build()

    def receipt_menu(self, menu, path, receipt):
        """Add the resume items of a kept receipt or a save slot to menu."""
        Gtk = self.Gtk
        busy = self.restore is not None
        self.item(menu, f'Resume everything: {self.counts_text(receipt)}', lambda: self.start_restore(path, []),
                  not busy)
        teammates = tr.summary(receipt)['teammates']
        if teammates:
            self.item(menu, f'Resume only the teammates ({teammates}), for leads that run again',
                      lambda: self.start_restore(path, ['--teammates-only']), not busy)
        if receipt.get('terminal', {}).get('grouping') == 'not determinable':
            self.item(menu, 'Window grouping was not determinable: tabs keep their order', sensitive=False)
        for number, window in enumerate(receipt.get('windows', ()), 1):
            claude = [t for t in window['tabs'] if t['kind'] == 'claude' and (t.get('claude') or {}).get('session')]
            names = ', '.join(tr.plain_title(t.get('title')) for t in claude[:2]) + (', …' if len(claude) > 2 else '')
            sub = Gtk.Menu()
            self.item(sub, f'Resume this window ({len(window["tabs"])} tabs)',
                      lambda n=number: self.start_restore(path, ['--window', str(n)]), not busy)
            if claude:
                sub.append(Gtk.SeparatorMenuItem())
            for tab in claude:
                session = tab['claude']['session']
                self.item(sub, f'Resume {tr.plain_title(tab.get("title")) or "untitled"} ({session[:8]})',
                          lambda u=session: self.start_restore(path, ['--session', u]), not busy)
            entry = Gtk.MenuItem(label=f'Window {number}: {len(window["tabs"])} tabs, {len(claude)} Claude'
                                       + (f': {names}' if names else ''))
            entry.set_submenu(sub)
            menu.append(entry)

    def build(self, state=None):
        Gtk = self.Gtk
        menu = Gtk.Menu()
        self.header = self.item(menu, self.header_text(), sensitive=False)
        self.item(menu, 'Save a snapshot now', self.save_snapshot)
        menu.append(Gtk.SeparatorMenuItem())
        archives, saves, self.state = state or self.menu_state()
        # The newest kept receipt with a Claude session or a teammate that does not run now
        # comes first, so the receipts written after a crash, which hold only what was opened
        # since, do not push it into the older list; without one, the newest.
        first = next((i for i, (_, _, m) in enumerate(archives) if m['sessions'] or m['teammates']), 0)
        if archives:
            path, receipt, m = archives[first]
            self.item(menu, self.kept_label(receipt, m), sensitive=False)
            self.receipt_menu(menu, path, receipt)
        else:
            self.item(menu, 'No receipt from before a crash yet', sensitive=False)
        if len(archives) > 1:
            older = Gtk.Menu()
            for path, receipt, m in archives[:first] + archives[first + 1:]:
                entry = Gtk.MenuItem(label=self.kept_label(receipt, m))
                sub = Gtk.Menu()
                self.receipt_menu(sub, path, receipt)
                entry.set_submenu(sub)
                older.append(entry)
            entry = Gtk.MenuItem(label='Older receipts')
            entry.set_submenu(older)
            menu.append(entry)
        if saves:
            slots = Gtk.Menu()
            for path, receipt in saves:
                when = receipt.get('saved_at') or receipt.get('taken_at')  # a receipt copied in by hand
                entry = Gtk.MenuItem(label=f'Saved {when}: {self.counts_text(receipt)}')
                sub = Gtk.Menu()
                self.receipt_menu(sub, path, receipt)
                sub.append(Gtk.SeparatorMenuItem())
                self.item(sub, 'Delete this snapshot', lambda p=path: self.delete_snapshot(p))
                entry.set_submenu(sub)
                slots.append(entry)
            entry = Gtk.MenuItem(label='Saved snapshots')
            entry.set_submenu(slots)
            menu.append(entry)
        menu.append(Gtk.SeparatorMenuItem())
        if self.restore:
            self.item(menu, f'Restore running since {self.restore[3]}…', sensitive=False)
        elif self.last_restore:
            log_path, line = self.last_restore
            self.item(menu, f'Last restore: {line}', lambda: self.open(log_path))
        self.item(menu, 'Open the receipts folder', lambda: self.open(self.recorder.store.root))
        menu.show_all()
        self.indicator.set_menu(menu)

    @staticmethod
    def open(path):
        subprocess.Popen(['gio', 'open', str(path)], stdin=subprocess.DEVNULL, start_new_session=True)

    def start_restore(self, receipt_path, selection):
        if self.restore:
            return
        restores = tr.state_dir() / 'restores'
        restores.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        log_path, summary = restores / f'{stamp}.log', restores / f'{stamp}.json'
        command = [sys.executable, '-I', '-B', str(RESTORE), str(receipt_path), *selection,
                   '--summary', str(summary), '--notify', '--bus-name', self.args.bus_name]
        with open(log_path, 'w') as out:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        log(f'restore started: {" ".join(command)}')
        self.restore = (process, log_path, summary, time.strftime('%H:%M:%S'))
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, process.pid, self.restore_done)
        self.build()

    def restore_done(self, pid, status):
        process, log_path, summary, _ = self.restore
        process.returncode = status
        line = f'ended with status {status}; open the log'
        try:
            line = json.loads(summary.read_text())['report'][0] + ' Open the log.'
        except (OSError, ValueError, KeyError, IndexError):
            pass
        self.restore, self.last_restore = None, (log_path, line)
        self.build()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--interval', type=float, default=3, help='seconds between scans (default 3)')
    parser.add_argument('--no-indicator', action='store_true', help='record receipts without the top-bar icon')
    parser.add_argument('--bus-name', default=tr.TERMINAL, help='the terminal server to watch')
    parser.add_argument('--state-dir', help='where receipts are kept (default ~/.local/state/crash-resume/receipts)')
    parser.add_argument('--print', action='store_true', help='print the receipt a scan reads now, and exit')
    args = parser.parse_args()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    store = tr.ReceiptStore(args.state_dir)
    recorder = Recorder(bus, args.bus_name, store)
    if args.print:
        current = store.read()
        identity = recorder.watch.server_identity()
        recorder.watch.set_server(identity, current.get('windows') if current else None)
        json.dump(tr.snapshot(recorder.watch, recorder.swarms), sys.stdout, indent=1, ensure_ascii=False)
        print()
        return

    # atspi_bus makes the registration and the subscription again on every connection it
    # opens, and opens a new one when the connection closes; its log lines say when.
    tr.atspi_bus.log = log
    try:
        tr.atspi_bus.register_event('window:activate')
        tr.atspi_bus.subscribe('org.a11y.atspi.Event.Window', 'Activate', recorder.on_activate)
    except GLib.Error as error:
        log(f'window focus events are not available yet ({error.message}); they start when the accessibility '
            'bus answers, and until then only the scans see which window has focus')
    recorder.start()

    def scan():
        try:
            recorder.scan()
        except Exception:  # noqa: BLE001 - one failed scan must not end the daemon
            log('scan failed:\n' + traceback.format_exc())
        return GLib.SOURCE_CONTINUE

    def scan_once():
        scan()
        return GLib.SOURCE_REMOVE

    def scan_soon(*_args):
        GLib.timeout_add(300, scan_once)

    bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus',
                         args.bus_name, Gio.DBusSignalFlags.NONE, scan_soon)
    GLib.timeout_add(int(args.interval * 1000), scan)
    scan()

    loop = GLib.MainLoop()
    indicator = None
    if not args.no_indicator:
        indicator = Indicator(recorder, args)

    def stop(*_args):
        # The login session is ending, or someone stopped the service: tabs may be closing
        # right now, so nothing more is written.
        recorder.stopping = True
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, stop)
    log(f'watching {args.bus_name}; receipts in {store.root}')
    loop.run()
    del indicator
    os._exit(0)


if __name__ == '__main__':
    main()
