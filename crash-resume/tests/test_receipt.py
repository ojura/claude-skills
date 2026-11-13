#!/usr/bin/env python3
"""Unit tests for the receipt daemon's decisions. Run: python3 -I -B tests/test_receipt.py"""
import collections
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).absolute().parent.parent / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import terminal_receipt as tr  # noqa: E402

daemon = tr.load_script('crash-resume-indicator.py')
restore = tr.load_script('restore-receipt.py')


class GroupTabs(unittest.TestCase):
    order = ['a', 'b', 'c', 'd', 'e', 'f']
    frames = {'F0': 2, 'F1': 3, 'F2': 1}

    def test_known_order_splits_exactly(self):
        windows, how = tr.group_tabs(self.order, self.frames, ['F2', 'F1', 'F0'], 3, {})
        self.assertEqual(windows, [('F2', ['a'], True), ('F1', ['b', 'c', 'd'], True), ('F0', ['e', 'f'], True)])
        self.assertEqual(how, 'exact')

    def test_one_window_of_unknown_order_is_exact(self):
        windows, how = tr.group_tabs(self.order, self.frames, ['F1', 'F0', 'F2'], 2, {})
        self.assertEqual(windows, [('F1', ['a', 'b', 'c'], True), ('F0', ['d', 'e'], True), ('F2', ['f'], True)])
        self.assertEqual(how, 'exact')

    def test_equal_counts_of_unknown_order_split_the_same(self):
        windows, how = tr.group_tabs(self.order, {'F0': 2, 'F1': 2, 'F2': 2}, ['F0', 'F1', 'F2'], 0, {})
        self.assertEqual([s for _, s, _ in windows], [['a', 'b'], ['c', 'd'], ['e', 'f']])
        self.assertEqual(how, 'exact')

    def test_unknown_order_without_evidence_is_not_determinable(self):
        windows, how = tr.group_tabs(self.order, self.frames, ['F1', 'F0', 'F2'], 1, {})
        self.assertEqual(how, 'not determinable')
        self.assertEqual([known for _, _, known in windows], [True, False, False])

    def test_previous_receipt_decides_the_split(self):
        prior = {'a': 'X', 'b': 'Y', 'c': 'Y', 'd': 'Y', 'e': 'Z', 'f': 'Z'}
        windows, how = tr.group_tabs(self.order, self.frames, ['F0', 'F1', 'F2'], 0, prior)
        self.assertEqual([s for _, s, _ in windows], [['a'], ['b', 'c', 'd'], ['e', 'f']])
        self.assertEqual(how, 'previous receipt')

    def test_previous_receipt_that_disagrees_leaves_it_open(self):
        prior = {'a': 'X', 'b': 'Y', 'c': 'Z', 'd': 'Z', 'e': 'Z', 'f': 'Z'}  # cuts after a and b: no order of 2,3,1 gives both
        _, how = tr.group_tabs(self.order, self.frames, ['F0', 'F1', 'F2'], 0, prior)
        self.assertEqual(how, 'not determinable')

    def test_counts_that_do_not_add_up_are_refused(self):
        self.assertIsNone(tr.group_tabs(self.order, {'F0': 2, 'F1': 3}, ['F0', 'F1'], 2, {}))


class FocusOrder(unittest.TestCase):
    def watch(self):
        w = tr.TerminalWatch(bus=None, bus_name='test')
        w.set_server((1, '1'))
        return w

    def test_frames_found_at_the_first_look_are_of_unknown_order(self):
        w = self.watch()
        w._note_frames({'A': {'active': False}, 'B': {'active': False}})
        self.assertEqual((w.mru, w.known), (['A', 'B'], 0))

    def test_focused_frame_goes_first_and_becomes_known(self):
        w = self.watch()
        w._note_frames({'A': {'active': False}, 'B': {'active': True}})
        self.assertEqual((w.mru, w.known), (['B', 'A'], 1))

    def test_activation_events_build_the_known_prefix(self):
        w = self.watch()
        w._note_frames({'A': {'active': False}, 'B': {'active': False}, 'C': {'active': False}})
        w.on_activate('C')
        w.on_activate('A')
        self.assertEqual((w.mru, w.known), (['A', 'C', 'B'], 2))
        w.on_activate('C')  # already known: moves to the front, the known count stays
        self.assertEqual((w.mru, w.known), (['C', 'A', 'B'], 2))

    def test_new_window_after_the_first_look_goes_first(self):
        w = self.watch()
        w._note_frames({'A': {'active': False}})
        w._note_frames({'A': {'active': False}, 'N': {'active': False}})
        self.assertEqual((w.mru, w.known), (['N', 'A'], 1))

    def test_closed_window_leaves(self):
        w = self.watch()
        w._note_frames({'A': {'active': False}})
        w.on_activate('B')
        w._note_frames({'A': {'active': False}})
        self.assertEqual((w.mru, w.known), (['A'], 0))


class FakeProc(tr.Proc):
    def __init__(self, pid, ppid, session, pgrp, argv, tpgid=0, env=None, cwd='/tmp'):
        self.pid, self.comm, self.ppid, self.session, self.pgrp = pid, os.path.basename(argv[0]), ppid, session, pgrp
        self.tty, self.tpgid, self.start, self._argv = 34816 + pid % 50, tpgid, '1', argv
        self._env, self._cwd = env or {}, cwd

    def environ(self, names=None):
        return {k: v for k, v in self._env.items() if names is None or k in names}

    def cwd(self):
        return self._cwd


def table(*procs):
    by_pid = {p.pid: p for p in procs}
    by_session = collections.defaultdict(list)
    for p in procs:
        by_session[p.session].append(p)
    return by_pid, by_session


class DescribeTab(unittest.TestCase):
    def test_idle_shell(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=10)
        tab = tr.describe_tab('s', shell, *table(shell), {})
        self.assertEqual(tab['kind'], 'shell')

    def test_foreground_pipeline_is_a_command(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=11)
        a = FakeProc(11, 10, 10, 11, ['grep', '-r', 'x y', '.'])
        b = FakeProc(12, 10, 10, 11, ['less'])
        child = FakeProc(13, 11, 10, 11, ['helper'])
        tab = tr.describe_tab('s', shell, *table(shell, a, b, child), {})
        self.assertEqual(tab['kind'], 'command')
        self.assertEqual(tab['command']['text'], "grep -r 'x y' . | less")

    def test_swarm_attach_as_a_job_or_as_the_tab_program(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=11)
        client = FakeProc(11, 10, 10, 11, ['tmux', '-L', 'claude-swarm-123', 'attach'])
        tab = tr.describe_tab('s', shell, *table(shell, client), {})
        self.assertEqual((tab['kind'], tab['swarm']), ('swarm-attach', {'socket': 'claude-swarm-123'}))
        direct = FakeProc(20, 1, 20, 20, ['tmux', '-L', 'claude-swarm-123', 'attach'], tpgid=20)
        self.assertEqual(tr.describe_tab('s', direct, *table(direct), {})['kind'], 'swarm-attach')

    def test_swarm_tab_after_a_restore(self):
        script = FakeProc(10, 1, 10, 10, ['/bin/zsh', '/x/swarm-attach.sh', '/run/f', 'claude-swarm-9'], tpgid=10)
        client = FakeProc(11, 10, 10, 10, ['tmux', '-L', 'claude-swarm-5', 'attach'])
        self.assertEqual(tr.describe_tab('s', script, *table(script, client), {})['swarm'], {'socket': 'claude-swarm-5'})
        self.assertEqual(tr.describe_tab('s', script, *table(script), {})['swarm'], {'socket': 'claude-swarm-9'})

    def test_claude_lead_with_team_and_proxy(self):
        script = FakeProc(10, 1, 10, 10, ['/bin/zsh', '/x/restore-tab.sh', 'session-abc', 'proxy'], tpgid=10)
        uuid = '7d659476-e65a-4f78-925c-45f75525aba7'
        claude = FakeProc(11, 10, 10, 10, ['claude', '--model', 'm', '--resume', uuid],
                          env={tr.TEAM_VARIABLE: 'session-abc', 'ANTHROPIC_BASE_URL': 'http://127.0.0.1:8317'})
        nested = FakeProc(12, 11, 10, 10, ['claude', '-p', 'hi'])
        tab = tr.describe_tab('s', script, *table(script, claude, nested), {})
        self.assertEqual(tab['kind'], 'claude')
        self.assertEqual((tab['claude']['pid'], tab['claude']['session'], tab['claude']['team'], tab['claude']['proxy']),
                         (11, uuid, 'session-abc', True))

    def test_team_of_a_new_session_and_of_a_resume_without_the_variable(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=11)
        fresh = FakeProc(11, 10, 10, 11, ['claude', '--model', 'fable'])
        registry = {11: {'sessionId': 'ac397c3a-3098-49ec-b84a-ee619f76bd0a'}}
        tab = tr.describe_tab('s', shell, *table(shell, fresh), registry)
        self.assertEqual(tab['claude']['team'], 'session-ac397c3a')
        picked = FakeProc(11, 10, 10, 11, ['claude', '--resume'])
        tab = tr.describe_tab('s', shell, *table(shell, picked), registry)
        self.assertIsNone(tab['claude']['team'])
        self.assertIn('not determinable', tab['claude']['team_source'])

    def test_lead_under_the_team_lead_identity_keeps_its_team(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=11)
        lead = FakeProc(11, 10, 10, 11, ['claude', '--resume', '7d659476-e65a-4f78-925c-45f75525aba7',
                                         '--agent-id', 'team-lead@session-feed', '--team-name', 'session-feed'])
        tab = tr.describe_tab('s', shell, *table(shell, lead), {})
        self.assertEqual(tab['claude']['team'], 'session-feed')
        kept, _ = restore.carried_flags(lead.argv, {'--agent-id': Flag('one', True), '--team-name': Flag('many', True)})
        self.assertEqual(kept, [])

    def test_claude_print_mode_is_a_command(self):
        shell = FakeProc(10, 1, 10, 10, ['zsh'], tpgid=11)
        oneshot = FakeProc(11, 10, 10, 11, ['claude', '-p', 'summarise'])
        self.assertEqual(tr.describe_tab('s', shell, *table(shell, oneshot), {})['kind'], 'command')


Flag = collections.namedtuple('Flag', 'scope valued')


class CarriedFlags(unittest.TestCase):
    table = {'--model': Flag('many', True), '--effort': Flag('many', True), '--plugin-dir': Flag('many', True),
             '--dangerously-skip-permissions': Flag('many', False), '--agent-id': Flag('one', True)}

    def test_keeps_forwarded_flags_and_drops_prompts_and_identity(self):
        argv = ['claude', '--model', 'x', '--plugin-dir', '/p', '--dangerously-skip-permissions', '--resume',
                'u', '--agent-id', 'a@t', '--effort=max', '--chrome', 'do this']
        kept, dropped = restore.carried_flags(argv, self.table)
        self.assertEqual(kept, ['--plugin-dir', '/p', '--dangerously-skip-permissions'])
        self.assertEqual(dropped, ['--chrome', 'do this'])

    def test_resume_without_a_value(self):
        kept, dropped = restore.carried_flags(['claude', '--resume', '--dangerously-skip-permissions'], self.table)
        self.assertEqual((kept, dropped), (['--dangerously-skip-permissions'], []))


class DryRun(unittest.TestCase):
    text = """agent    append-fix@session-788f79ee
session  f25baffb-a012-4e4c-8c14-1f527c0b1eb8
via      agentName+teamName stamps
socket   claude-swarm-486495  [live pane %0 of pid 432837] (live, 0 clients attached)
command  /home/juraj/.local/bin/claude --resume f25baffb-a012-4e4c-8c14-1f527c0b1eb8 --agent-id append-fix@s --agent-name \\
           append-fix --team-name s --model \\
           claude-opus-5-5 --effort max --dangerously-skip-permissions

noop     append-fix@session-788f79ee is already running in pane %0 (pid 432837)
"""

    def test_reads_session_socket_and_command(self):
        facts = restore.dry_run_facts(self.text)
        self.assertEqual(facts['session'], 'f25baffb-a012-4e4c-8c14-1f527c0b1eb8')
        self.assertEqual(facts['socket'], 'claude-swarm-486495')
        self.assertTrue(facts['running'])
        self.assertEqual(tr.flag_value(facts['command'], '--model'), 'claude-opus-5-5')
        self.assertEqual(tr.flag_value(facts['command'], '--effort'), 'max')


def receipt(pid, screens, sessions=(), taken=1.0, boot='b'):
    tabs = [{'screen': s, 'kind': 'shell', 'cwd': '/tmp', 'title': s} for s in screens]
    for tab, session in zip(tabs, sessions):
        tab.update(kind='claude', claude={'session': session, 'team': 't', 'proxy': False, 'pid': 9})
    return {'format': 1, 'taken_epoch': taken, 'taken_at': tr.local_time(taken), 'boot_id': boot,
            'terminal': {'running': pid is not None, 'pid': pid, 'start': '1' if pid else None, 'grouping': 'exact'},
            'windows': [{'frame': 'F', 'selected': 0, 'known': True, 'tabs': tabs}] if tabs else [], 'swarms': []}


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = tr.ReceiptStore(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_synced_write_leaves_only_the_file(self):
        self.store.write_current(receipt(1, ['a']))
        self.assertEqual(sorted(p.name for p in Path(self.dir.name).iterdir()), ['current.json'])
        self.assertEqual(self.store.read()['windows'][0]['tabs'][0]['screen'], 'a')

    def test_archive_once_and_keep_the_newest(self):
        first = receipt(1, ['a'], taken=10)
        self.store.archive(first, 'the terminal server ended')
        self.store.archive(first, 'the terminal server ended')
        self.assertEqual(len(self.store.archives()), 1)
        for i in range(tr.ReceiptStore.KEEP + 3):
            self.store.archive(receipt(1, ['a'], taken=100 + i), 'x')
        kept = self.store.archives()
        self.assertEqual(len(kept), tr.ReceiptStore.KEEP)
        self.assertEqual(kept[0][1]['taken_epoch'], 100 + tr.ReceiptStore.KEEP + 2)

    def test_save_slots_stay_newest_first(self):
        first = self.store.save(receipt(1, ['a'], taken=10), at=1000)
        same_second = self.store.save(receipt(1, ['b'], taken=11), at=1000.5)
        newest = self.store.save(receipt(1, ['c'], taken=5), at=2000)
        self.assertNotEqual(first, same_second)
        for i in range(tr.ReceiptStore.KEEP + 3):
            self.store.archive(receipt(1, ['a'], taken=100 + i), 'x')
        saves = self.store.saves()
        self.assertEqual([p for p, _ in saves], [newest, same_second, first])
        self.assertEqual(saves[0][1]['saved_at'], tr.local_time(2000))
        self.assertEqual(saves[0][1]['windows'][0]['tabs'][0]['screen'], 'c')

    def test_delete_takes_only_a_save_slot(self):
        slot = self.store.save(receipt(1, ['a']), at=1000)
        kept = self.store.archive(receipt(1, ['a']), 'x')
        with self.assertRaises(ValueError):
            self.store.delete_save(kept)
        self.assertTrue(kept.exists())
        self.store.delete_save(slot)
        self.assertEqual(self.store.saves(), [])


class Recorder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = tr.ReceiptStore(self.dir.name)
        self.script = []
        self.saved = tr.snapshot, tr.boot_id
        tr.snapshot = lambda watch, swarms: self.script.pop(0)
        tr.boot_id = lambda: 'b'

    def tearDown(self):
        tr.snapshot, tr.boot_id = self.saved
        self.dir.cleanup()

    def recorder(self, server=(1, '1')):
        r = daemon.Recorder(bus=None, bus_name='test', store=self.store)
        r.watch.server_identity = lambda: server
        return r

    def test_a_loss_is_written_only_when_the_next_scan_confirms_it(self):
        r = self.recorder()
        self.script = [receipt(1, ['a', 'b'], ['u1', 'u2']), receipt(1, ['a'], ['u1']), receipt(1, ['a'], ['u1'])]
        r.scan()
        r.scan()
        self.assertEqual(len(self.store.read()['windows'][0]['tabs']), 2)
        r.scan()
        self.assertEqual(len(self.store.read()['windows'][0]['tabs']), 1)
        self.assertEqual(self.store.archives(), [])

    def test_server_crash_keeps_the_receipt_from_before_the_tabs_went(self):
        r = self.recorder()
        before = receipt(1, ['a', 'b', 'c'], ['u1', 'u2', 'u3'])
        self.script = [before, receipt(1, ['a']), receipt(None, [])]
        r.scan()
        r.scan()  # tabs vanishing while the server still runs: not written yet
        r.scan()  # the server is gone: the receipt from before is kept
        kept = self.store.archives()
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(kept[0][1]['windows'][0]['tabs']), 3)
        self.assertEqual(self.store.read()['windows'], [])

    def test_closing_every_tab_keeps_the_receipt_while_the_server_runs(self):
        r = self.recorder()
        self.script = [receipt(1, ['a', 'b'], ['u1', 'u2']), receipt(1, []), receipt(1, [])]
        r.scan()
        r.scan()
        r.scan()
        kept = self.store.archives()
        self.assertEqual([k['archive_reason'] for _, k in kept], ['every tab closed while the terminal server ran'])
        self.assertEqual(len(kept[0][1]['windows'][0]['tabs']), 2)
        self.assertEqual(self.store.read()['windows'], [])

    def test_ending_every_claude_session_keeps_the_receipt(self):
        r = self.recorder()
        self.script = [receipt(1, ['a', 'b'], ['u1']), receipt(1, ['a', 'b']), receipt(1, ['a', 'b'])]
        r.scan()
        r.scan()
        r.scan()
        self.assertEqual([k['archive_reason'] for _, k in self.store.archives()],
                         ['every Claude Code session ended while the terminal server ran'])

    def test_closing_one_of_several_tabs_is_not_kept(self):
        r = self.recorder()
        self.script = [receipt(1, ['a', 'b'], ['u1', 'u2']), receipt(1, ['a'], ['u1']), receipt(1, ['a'], ['u1'])]
        r.scan()
        r.scan()
        r.scan()
        self.assertEqual(self.store.archives(), [])

    def test_start_keeps_a_receipt_of_a_server_that_no_longer_runs(self):
        self.store.write_current(receipt(1, ['a'], ['u1']))
        r = self.recorder(server=(2, '7'))
        r.start()
        self.assertEqual(len(self.store.archives()), 1)
        self.assertIsNone(r.last)

    def test_start_continues_with_a_receipt_of_the_running_server(self):
        self.store.write_current(receipt(1, ['a'], ['u1']))
        r = self.recorder(server=(1, '1'))
        r.start()
        self.assertEqual(self.store.archives(), [])
        self.assertEqual(r.watch.prior, {'a': 'F'})

    def test_a_guessed_split_is_not_evidence_after_a_restart(self):
        guessed = receipt(1, ['a'], ['u1'])
        guessed['windows'][0]['known'] = False
        self.store.write_current(guessed)
        r = self.recorder(server=(1, '1'))
        r.start()
        self.assertEqual(r.watch.prior, {})

    def test_titles_alone_wait_for_the_refresh(self):
        r = self.recorder()
        a, b = receipt(1, ['a'], ['u1']), receipt(1, ['a'], ['u1'])
        b['windows'][0]['tabs'][0]['title'] = '◐ busy'
        self.script = [a, b]
        r.scan()
        written = self.store.current.stat().st_mtime_ns
        r.scan()
        self.assertEqual(self.store.current.stat().st_mtime_ns, written)

    def test_save_now_saves_a_fresh_scan(self):
        r = self.recorder()
        r.last = receipt(1, ['a'], ['u1'], taken=5)
        self.script = [receipt(1, ['a', 'b'], ['u1', 'u2'], taken=9)]
        path, saved, fresh = r.save_now()
        self.assertTrue(fresh)
        self.assertEqual(self.store.read(path)['taken_epoch'], 9)

    def test_save_now_falls_back_to_the_newest_receipt(self):
        r = self.recorder()
        r.last = receipt(1, ['a'], ['u1'], taken=5)
        self.script = [None]
        path, saved, fresh = r.save_now()
        self.assertFalse(fresh)
        self.assertEqual(self.store.read(path)['taken_epoch'], 5)

    def test_save_now_skips_an_empty_desktop(self):
        r = self.recorder()
        self.script = [receipt(1, [])]
        self.assertIsNone(r.save_now())
        self.assertEqual(self.store.saves(), [])

    def test_stopping_writes_nothing(self):
        r = self.recorder()
        r.stopping = True
        self.script = [receipt(1, ['a'])]
        r.scan()
        self.assertFalse(self.store.current.exists())


if __name__ == '__main__':
    unittest.main(verbosity=1)
