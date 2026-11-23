"""Check that atspi_bus keeps a caller's event registrations and subscriptions when its
connection closes. A private dbus-daemon stands in for the accessibility bus, with a
stand-in registry that records each RegisterEvent and an application that sends events."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import unittest
from unittest import mock

try:
    from gi.repository import Gio, GLib
except ImportError:
    Gio = GLib = None

WINDOW = 'org.a11y.atspi.Event.Window'
REGISTRY_XML = """<node><interface name="org.a11y.atspi.Registry">
<method name="RegisterEvent"><arg type="s" direction="in"/></method>
</interface></node>"""
FLAGS = None if Gio is None else (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                                  | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)


def load_module():
    filename = Path(__file__).resolve().parents[1] / 'atspi_bus.py'
    spec = importlib.util.spec_from_file_location('reconnect_test_atspi_bus', filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Registry(threading.Thread):
    """The stand-in registry, in a thread with its own main loop: atspi_bus waits for the
    reply to RegisterEvent in a blocking call, so the registry cannot answer from the
    test's main context."""

    def __init__(self, address):
        super().__init__(daemon=True)
        self.address, self.registered, self.ready = address, [], threading.Event()

    def run(self):
        context = GLib.MainContext()
        context.push_thread_default()
        self.loop = GLib.MainLoop(context)
        self.connection = Gio.DBusConnection.new_for_address_sync(self.address, FLAGS, None, None)
        self.connection.register_object('/org/a11y/atspi/registry',
                                        Gio.DBusNodeInfo.new_for_xml(REGISTRY_XML).interfaces[0],
                                        self.on_call, None, None)
        self.connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                  'RequestName', GLib.Variant('(su)', ('org.a11y.atspi.Registry', 0)),
                                  GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None)
        self.ready.set()
        self.loop.run()
        self.connection.close_sync(None)

    def on_call(self, _connection, sender, _path, _interface, _method, params, invocation):
        self.registered.append((sender, params.unpack()[0]))
        invocation.return_value(None)

    def stop(self):
        self.loop.get_context().invoke_full(GLib.PRIORITY_DEFAULT, lambda: self.loop.quit() or False)
        self.join(5)


def pump(done, seconds=5.0):
    """Run the default main context until done() is true or the time runs out."""
    context, end = GLib.MainContext.default(), time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        while context.iteration(False):
            pass
        time.sleep(0.01)
    return done()


@unittest.skipIf(GLib is None or shutil.which('dbus-daemon') is None, 'needs python3-gi and dbus-daemon')
class Reconnect(unittest.TestCase):
    def setUp(self):
        self.daemon = subprocess.Popen(['dbus-daemon', '--session', '--nofork', '--print-address'],
                                       stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.daemon.wait)
        self.addCleanup(self.daemon.terminate)
        self.address = self.daemon.stdout.readline().strip()
        self.registry = Registry(self.address)
        self.registry.start()
        self.addCleanup(self.registry.stop)
        self.assertTrue(self.registry.ready.wait(5), 'the stand-in registry did not start')
        self.registered = self.registry.registered  # (sender, event type) as the registry received them
        self.app = self.connect()
        self.m = load_module()
        self.m.RECONNECT_SECONDS = 0.1
        self.logs = []
        self.m.log = self.logs.append
        self.addCleanup(self.m.close)
        self.got = []
        patch = mock.patch.dict(os.environ, {'AT_SPI_BUS_ADDRESS': self.address})
        patch.start()
        self.addCleanup(patch.stop)

    def connect(self):
        connection = Gio.DBusConnection.new_for_address_sync(self.address, FLAGS, None, None)
        self.addCleanup(connection.close_sync, None)
        return connection

    def on_event(self, sender, path):
        self.got.append((sender, path))

    def send_event(self, expected):
        self.app.emit_signal(None, '/org/a11y/atspi/accessible/7', WINDOW, 'Activate',
                             GLib.Variant('(siiva{sv})', ('', 0, 0, GLib.Variant('i', 0), {})))
        self.assertTrue(pump(lambda: len(self.got) >= expected), f'event {expected} did not arrive')
        pump(lambda: False, 0.2)  # a second subscription would deliver the event twice
        self.assertEqual(len(self.got), expected)
        self.assertEqual(self.got[-1], (self.app.get_unique_name(), '/org/a11y/atspi/accessible/7'))

    def test_events_keep_coming_after_the_connection_closes(self):
        self.m.register_event('window:activate')
        self.m.subscribe(WINDOW, 'Activate', self.on_event)
        first = self.m.bus()
        self.assertTrue(pump(lambda: len(self.registered) == 1))
        self.assertEqual(self.registered, [(first.get_unique_name(), 'window:activate')])
        self.send_event(1)

        first.close_sync(None)  # closed without close(), as when the bus goes away
        self.assertTrue(pump(lambda: len(self.registered) == 2), 'the new connection did not register again')
        second = self.m.bus()
        self.assertIsNot(second, first)
        self.assertEqual(self.registered[1], (second.get_unique_name(), 'window:activate'))
        self.send_event(2)
        self.assertTrue(any('closed' in line for line in self.logs), self.logs)
        self.assertTrue(any('open again' in line for line in self.logs), self.logs)

    def test_each_registration_and_subscription_is_made_once_per_connection(self):
        self.m.subscribe(WINDOW, 'Activate', self.on_event)  # opens the first connection
        self.m.register_event('window:activate')
        self.m.register_event('window:activate')
        self.assertTrue(pump(lambda: len(self.registered) == 1))
        self.send_event(1)

        self.m.close()  # an explicit close does not reconnect; the next call does
        pump(lambda: False, 0.3)
        self.assertEqual(len(self.registered), 1)
        self.m.bus()
        self.assertEqual(len(self.registered), 2)
        self.send_event(2)

    def test_a_bus_that_answers_later_gets_the_registration(self):
        with mock.patch.dict(os.environ, {'AT_SPI_BUS_ADDRESS': 'unix:path=/nonexistent/at-spi-bus'}):
            with self.assertRaises(GLib.Error):
                self.m.register_event('window:activate')
            with self.assertRaises(GLib.Error):
                self.m.subscribe(WINDOW, 'Activate', self.on_event)
        self.assertTrue(pump(lambda: len(self.registered) == 1), 'the reconnect did not register')
        self.send_event(1)
        # the first failure went to the caller; the log has the reconnect
        self.assertTrue(any('open again' in line for line in self.logs), self.logs)


if __name__ == '__main__':
    unittest.main()
