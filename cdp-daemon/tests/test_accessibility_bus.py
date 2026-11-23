"""Check that clear_modals reads Chrome's tree through atspi_bus and contacts no
other application. An owned fake bus answers the D-Bus calls."""
import importlib.util
from pathlib import Path
import unittest
from unittest import mock

try:
    from gi.repository import GLib
except ImportError:
    GLib = None

CHROME, SHELL = ':1.5', ':1.3'


def load_modals():
    filename = Path(__file__).resolve().parents[1] / 'clear_modals.py'
    spec = importlib.util.spec_from_file_location('bus_test_clear_modals', filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeBus:
    """The registry, the bus daemon, a Chrome application with the consent
    dialog, and a second application standing in for GNOME Shell."""

    def __init__(self, modals):
        self.m = modals.atspi_bus
        self.calls = []
        self.pressed = 0
        root = self.m.ROOT_PATH
        self.nodes = {
            (CHROME, root): ('Google Chrome', 'application', ['/c/frame'], None),
            (CHROME, '/c/frame'): ('Chrome', 'frame', ['/c/dialog', '/c/page'], None),
            (CHROME, '/c/dialog'): ('Allow remote debugging?', 'dialog', ['/c/allow'], None),
            (CHROME, '/c/allow'): ('Allow', 'push button', [], 'press'),
            (CHROME, '/c/page'): ('Allow remote debugging?', 'document web', [], None),
            (SHELL, root): ('gnome-shell', 'application', [], None),
        }

    def is_closed(self):
        return False

    def call_sync(self, bus_name, path, interface, method, args, reply_type, flags, timeout, cancellable):
        self.calls.append((bus_name, path, interface, method))
        m = self.m
        if bus_name == m.REGISTRY and method == 'GetChildren':
            return GLib.Variant('(a(so))', ([(SHELL, m.ROOT_PATH), (CHROME, m.ROOT_PATH)],))
        if bus_name == 'org.freedesktop.DBus' and method == 'GetConnectionUnixProcessID':
            return GLib.Variant('(u)', ({SHELL: 100, CHROME: 200}[args.unpack()[0]],))
        name, role, children, action = self.nodes[(bus_name, path)]
        if method == 'Get':
            prop = args.unpack()[1]
            value = GLib.Variant('s', name) if prop == 'Name' else GLib.Variant('i', 1 if action else 0)
            return GLib.Variant('(v)', (value,))
        if method == 'GetInterfaces':
            interfaces = [m.ACCESSIBLE] + ([m.ACTION] if action else [])
            return GLib.Variant('(as)', (interfaces,))
        if method == 'GetRoleName':
            return GLib.Variant('(s)', (role,))
        if method == 'GetChildren':
            return GLib.Variant('(a(so))', ([(bus_name, child) for child in children],))
        if method == 'GetRelationSet':
            return GLib.Variant('(a(ua(so)))', ([],))
        if method == 'GetName':
            return GLib.Variant('(s)', (action,))
        if method == 'DoAction':
            self.pressed += 1
            return GLib.Variant('(b)', (True,))
        raise AssertionError(f'unexpected call {method} on {bus_name}{path}')


@unittest.skipIf(GLib is None, 'needs system Python with python3-gi')
class AccessibilityBusTests(unittest.TestCase):
    def setUp(self):
        self.modals = load_modals()
        self.bus = FakeBus(self.modals)
        exe = {100: 'gnome-shell', 200: 'chrome'}
        bus = self.modals.atspi_bus
        for patch in (mock.patch.object(bus, 'bus', return_value=self.bus),
                      mock.patch.object(bus, 'process_exe', side_effect=exe.get)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_desktop_lists_only_chrome_and_asks_only_the_registry_and_bus_daemon(self):
        desktop = self.modals.desktop()
        root = self.modals.atspi_bus.ROOT_PATH
        self.assertEqual([(a.bus_name, a.path) for a in desktop.applications], [(CHROME, root)])
        self.assertEqual({c[0] for c in self.bus.calls}, {self.modals.atspi_bus.REGISTRY, 'org.freedesktop.DBus'})

    def test_scan_presses_allow_and_never_contacts_another_application(self):
        events = []
        completed = self.modals.scan_and_press(lambda event, **metadata: events.append((event, metadata)))
        self.assertEqual((completed, self.bus.pressed), (1, 1))
        self.assertNotIn(SHELL, {c[0] for c in self.bus.calls})
        finished = [m for e, m in events if e == 'scan_finished'][0]
        self.assertEqual((finished['chrome_applications'], finished['document_subtrees_skipped']), (1, 1))

    def test_health_reads_only_chrome(self):
        self.assertEqual(self.modals.chrome_accessibility_health(), (True, True))
        self.assertNotIn(SHELL, {c[0] for c in self.bus.calls})

    def test_state_selection_and_index_read_the_node_itself(self):
        node = self.modals.Node(CHROME, '/c/dialog')
        replies = {'GetState': GLib.Variant('(au)', ([1 << 1, 0],)),
                   'GetSelectedChild': GLib.Variant('((so))', ((CHROME, '/c/allow'),)),
                   'GetIndexInParent': GLib.Variant('(i)', (0,))}
        with mock.patch.object(self.bus, 'call_sync', side_effect=lambda b, p, i, m, *rest: replies[m]):
            self.assertTrue(node.has_state(self.modals.atspi_bus.STATE_ACTIVE))
            self.assertFalse(node.has_state(2))
            self.assertEqual(node.get_selected_child(0).path, '/c/allow')
            self.assertEqual(node.get_index_in_parent(), 0)

    def test_interfaces_decide_the_action_and_text_objects(self):
        allow, frame = self.modals.Node(CHROME, '/c/allow'), self.modals.Node(CHROME, '/c/frame')
        self.assertIs(allow.get_action_iface(), allow)
        self.assertIsNone(frame.get_action_iface())
        self.assertIsNone(frame.get_text_iface())

    def test_an_application_that_left_the_bus_is_skipped(self):
        def gone(bus_name):
            if bus_name == SHELL:
                raise GLib.Error('the name has no owner')
            return 200
        with mock.patch.object(self.modals.atspi_bus, 'owner_pid', side_effect=gone):
            self.assertEqual(len(self.modals.desktop().applications), 1)


if __name__ == '__main__':
    unittest.main()
