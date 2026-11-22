#!/usr/bin/env python3
"""Tests of the indicator's menu, away from the user's top bar.

usage: env -u WAYLAND_DISPLAY GDK_BACKEND=x11 dbus-run-session -- xvfb-run -a python3 -I -B tests/test_indicator.py

dbus-run-session gives the test its own session bus, which does not have the top bar's
StatusNotifierWatcher, and xvfb-run its own X display, so the icon and the menu do not
appear on the desktop. The test refuses to run on the user's own session bus.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).absolute().parent.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))
if os.environ.get('DBUS_SESSION_BUS_ADDRESS', '').endswith(f'/run/user/{os.getuid()}/bus') or os.environ.get('WAYLAND_DISPLAY'):
    sys.exit('test_indicator: run it under dbus-run-session and xvfb-run, as the docstring shows')

import terminal_receipt as tr  # noqa: E402

daemon = tr.load_script('crash-resume-indicator.py')


def receipt(taken, sessions):
    tabs = [{'screen': f's{i}', 'kind': 'claude', 'cwd': '/tmp', 'title': f'✳ lead {i}',
             'claude': {'session': u, 'team': f'session-{u[:8]}', 'proxy': False, 'pid': 1}}
            for i, u in enumerate(sessions)]
    tabs.append({'screen': 'sh', 'kind': 'shell', 'cwd': '/tmp', 'title': 'shell'})
    return {'format': 1, 'taken_epoch': taken, 'taken_at': tr.local_time(taken), 'boot_id': 'b',
            'terminal': {'running': True, 'pid': 5, 'start': '1', 'grouping': 'exact'},
            'windows': [{'frame': 'F', 'selected': 0, 'tabs': tabs}], 'swarms': []}


class FakePopen:
    started = []

    def __init__(self, argv, **_kwargs):
        FakePopen.started.append(argv)
        self.pid = os.getpid()


class Menu(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        os.environ['XDG_STATE_HOME'] = self.dir.name
        store = tr.ReceiptStore(Path(self.dir.name) / 'receipts')
        self.old = store.archive(receipt(100, ['11111111-1111-4111-8111-111111111111']), 'the terminal server ended')
        self.new = store.archive(receipt(200, ['22222222-2222-4222-8222-222222222222',
                                               '33333333-3333-4333-8333-333333333333']), 'the terminal server ended')
        recorder = daemon.Recorder(bus=None, bus_name='org.gnome.Terminal', store=store)
        recorder.last = receipt(300, ['44444444-4444-4444-8444-444444444444'])
        args = type('Args', (), {'bus_name': 'org.gnome.Terminal'})()
        self.indicator = daemon.Indicator(recorder, args)
        daemon.subprocess.Popen = FakePopen
        daemon.GLib.child_watch_add = lambda *a: None
        FakePopen.started.clear()
        self.store = store
        self.saved_snapshot = tr.snapshot
        self.scan = receipt(400, ['55555555-5555-4555-8555-555555555555'])
        tr.snapshot = lambda watch, swarms: self.scan

    def tearDown(self):
        tr.snapshot = self.saved_snapshot
        self.dir.cleanup()

    def labels(self, menu):
        found = []
        for item in menu.get_children():
            label = item.get_label() if hasattr(item, 'get_label') else None
            if label:
                found.append((label, item))
            sub = item.get_submenu() if hasattr(item, 'get_submenu') else None
            if sub:
                found += self.labels(sub)
        return found

    def test_menu_lists_the_newest_receipt_and_the_older_one(self):
        labels = [label for label, _ in self.labels(self.indicator.indicator.get_menu())]
        self.assertTrue(labels[0].startswith('Receipt taken '), labels[0])
        self.assertIn(f'From {tr.local_time(200)}, kept when the terminal server ended', labels)
        self.assertIn('Resume everything: 1 windows, 3 tabs, 2 Claude sessions, 0 teammates', labels)
        self.assertIn('Window 1: 3 tabs, 2 Claude: lead 0, lead 1', labels)
        self.assertIn('Resume lead 1 (33333333)', labels)
        self.assertIn('Older receipts', labels)

    def test_items_start_the_restore_of_their_receipt(self):
        items = dict(self.labels(self.indicator.indicator.get_menu()))
        items['Resume lead 1 (33333333)'].activate()
        argv = FakePopen.started[-1]
        self.assertEqual(argv[3:7], [str(SCRIPTS / 'restore-receipt.py'), str(self.new), '--session',
                                     '33333333-3333-4333-8333-333333333333'])
        self.assertIn('--notify', argv)
        labels = [label for label, _ in self.labels(self.indicator.indicator.get_menu())]
        self.assertTrue(any(label.startswith('Restore running since') for label in labels))
        busy = dict(self.labels(self.indicator.indicator.get_menu()))
        self.assertFalse(busy['Resume lead 1 (33333333)'].get_sensitive())

    def test_restore_end_shows_its_report(self):
        items = dict(self.labels(self.indicator.indicator.get_menu()))
        items['Resume this window (3 tabs)'].activate()
        summary = Path(FakePopen.started[-1][FakePopen.started[-1].index('--summary') + 1])
        summary.write_text(json.dumps({'report': ['1 windows with 3 tabs opened.']}))
        self.indicator.restore_done(0, 0)
        labels = [label for label, _ in self.labels(self.indicator.indicator.get_menu())]
        self.assertIn('Last restore: 1 windows with 3 tabs opened. Open the log.', labels)

    def items(self):
        return dict(self.labels(self.indicator.indicator.get_menu()))

    def notifications(self):
        return [argv[2:] for argv in FakePopen.started if argv[0] == 'notify-send']

    def test_save_keeps_a_slot_and_lists_it(self):
        self.items()['Save a snapshot now'].activate()
        [(path, slot)] = self.store.saves()
        self.assertEqual(slot['taken_epoch'], 400)
        self.assertEqual(self.notifications(), [['Snapshot saved', '1 windows, 2 tabs, 1 Claude sessions, 0 teammates']])
        items = self.items()
        self.assertIn('Saved snapshots', items)
        self.assertIn(f'Saved {slot["saved_at"]}: 1 windows, 2 tabs, 1 Claude sessions, 0 teammates', items)
        items['Resume lead 0 (55555555)'].activate()
        argv = FakePopen.started[-1]
        self.assertEqual(argv[3:7], [str(SCRIPTS / 'restore-receipt.py'), str(path), '--session',
                                     '55555555-5555-4555-8555-555555555555'])

    def test_teammates_only_item_restores_the_teammates_of_its_receipt(self):
        store = self.indicator.recorder.store
        swarmed = receipt(500, ['66666666-6666-4666-8666-666666666666'])
        swarmed['swarms'] = [{'socket': 'claude-swarm-1', 'panes': [
            {'pane': '%0', 'pid': 7, 'agent_id': 'mate@session-66666666', 'team': 'session-66666666'}]}]
        path = store.archive(swarmed, 'the terminal server ended')
        self.indicator.build()
        items = self.items()
        self.assertNotIn('Resume only the teammates (0), for leads that run again', items)
        items['Resume only the teammates (1), for leads that run again'].activate()
        argv = FakePopen.started[-1]
        self.assertEqual(argv[3:6], [str(SCRIPTS / 'restore-receipt.py'), str(path), '--teammates-only'])

    def test_delete_removes_the_slot_from_the_menu(self):
        self.items()['Save a snapshot now'].activate()
        self.items()['Delete this snapshot'].activate()
        self.assertEqual(self.store.saves(), [])
        self.assertNotIn('Saved snapshots', self.items())

    def test_save_falls_back_to_the_newest_receipt(self):
        self.scan = None
        self.items()['Save a snapshot now'].activate()
        [(_, slot)] = self.store.saves()
        self.assertEqual(slot['taken_epoch'], 300)
        [[title, body]] = self.notifications()
        self.assertEqual(title, 'Snapshot saved')
        self.assertIn(f'this is the receipt taken {tr.local_time(300)[11:]}', body)

    def test_save_with_nothing_open_saves_nothing(self):
        self.scan = receipt(400, [])
        self.scan['windows'] = []
        self.items()['Save a snapshot now'].activate()
        self.assertEqual(self.store.saves(), [])
        self.assertEqual(self.notifications(), [['Snapshot not saved', 'No terminal tab or tmux teammate is open.']])


if __name__ == '__main__':
    unittest.main(verbosity=1)
