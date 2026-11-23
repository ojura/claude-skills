"""Read accessibility trees over the AT-SPI bus with plain D-Bus calls, one chosen
application at a time.

libatspi asks an application for its whole accessibility cache (GetItems) the first
time it touches that application: Atspi.get_desktop() does it for every application
on the desktop, and every event libatspi delivers does it for the sending application
(get_application in at-spi2-core's atspi/atspi-misc.c). GNOME Shell 46 can crash with
SIGSEGV while it answers that request, walking a cache entry that points to a freed
object, and the crash ends the graphical session.

This module lists the applications through the registry and finds the process that
owns each through the bus daemon. Neither request reaches an application, so a
caller can choose by process which applications to read, and only those get calls.
Events arrive as D-Bus signals and are matched on the sender's process the same way.

Event registrations and signal subscriptions belong to one connection. The module
keeps a list of them and makes each again on every connection it opens, and when the
connection closes while a caller wants events, it opens a new one from the main loop.

Node has libatspi's method names for the calls its users make, so code written
against libatspi accessibles reads the same.
"""
import os

from gi.repository import Gio, GLib

REGISTRY = 'org.a11y.atspi.Registry'
REGISTRY_PATH = '/org/a11y/atspi/registry'
ROOT_PATH = '/org/a11y/atspi/accessible/root'
NULL_PATH = '/org/a11y/atspi/null'
ACCESSIBLE = 'org.a11y.atspi.Accessible'
ACTION = 'org.a11y.atspi.Action'
SELECTION = 'org.a11y.atspi.Selection'
TEXT = 'org.a11y.atspi.Text'
# AtspiStateType numbers
STATE_ACTIVE = 1
STATE_EDITABLE = 7
STATE_SHOWING = 25
CALL_TIMEOUT_MS = 2000
RECONNECT_SECONDS = 5.0
# callable(message): a caller that keeps a log sets it to hear when the connection closes
# and when a new one has its registrations and subscriptions again
log = None

_bus = None
_events = []  # event types registered with the registry, such as 'window:activate'
_subscriptions = []  # (interface, member, callback)
_reconnect = None  # the GLib source of a pending reconnect


def _report(message):
    if log is not None:
        log(message)


def _open():
    address = os.environ.get('AT_SPI_BUS_ADDRESS')
    if not address:
        session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        address = session.call_sync('org.a11y.Bus', '/org/a11y/bus', 'org.a11y.Bus', 'GetAddress', None,
                                    GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS,
                                    None).unpack()[0]
    return Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


def _register(connection, event_type):
    connection.call_sync(REGISTRY, REGISTRY_PATH, REGISTRY, 'RegisterEvent', GLib.Variant('(s)', (event_type,)),
                         None, Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)


def _subscribe(connection, interface, member, callback):
    connection.signal_subscribe(None, interface, member, None, None, Gio.DBusSignalFlags.NONE,
                                lambda _c, sender, path, _i, _m, _p: callback(sender, path))


def bus():
    """The accessibility bus connection: AT_SPI_BUS_ADDRESS when set, else the address
    org.a11y.Bus gives on the session bus. Reused until it closes. A new connection gets
    every event registration and subscription made so far before it is returned."""
    global _bus
    if _bus is None or _bus.is_closed():
        connection = _open()
        try:
            for event_type in _events:
                _register(connection, event_type)
            for subscription in _subscriptions:
                _subscribe(connection, *subscription)
        except GLib.Error:
            connection.close_sync(None)
            raise
        connection.connect('closed', _on_closed)
        _bus = connection
    return _bus


def close():
    """Close the accessibility bus connection; the next call opens a new one, with the
    event registrations and subscriptions made so far."""
    global _bus
    connection, _bus = _bus, None
    if connection is not None and not connection.is_closed():
        connection.close_sync(None)


def _on_closed(connection, _peer_vanished, error):
    """The connection closed without close(): with events wanted, open a new one."""
    if connection is _bus and (_events or _subscriptions):
        _report(f'the accessibility bus connection closed ({error.message if error else "without an error"}); '
                f'opening a new one in {RECONNECT_SECONDS:g} s')
        _schedule_reconnect()


def _schedule_reconnect():
    global _reconnect
    if _reconnect is None:
        _reconnect = GLib.timeout_add(int(RECONNECT_SECONDS * 1000), _try_reconnect, [False])


def _try_reconnect(failed_before):
    global _reconnect
    try:
        bus()
    except GLib.Error as error:
        if not failed_before[0]:
            _report(f'opening the accessibility bus failed ({error.message}); '
                    f'trying again every {RECONNECT_SECONDS:g} s')
            failed_before[0] = True
        return GLib.SOURCE_CONTINUE
    _reconnect = None
    _report('the accessibility bus connection is open again, with its event registrations and subscriptions')
    return GLib.SOURCE_REMOVE


def _make(action):
    """Make a registration or subscription that the lists already hold. Without an open
    connection, bus() opens one and makes all of them. When it fails on the open
    connection, that connection is closed, so the next one makes it again; in both cases a
    failure starts the reconnect, which keeps trying from the main loop."""
    try:
        if _bus is None or _bus.is_closed():
            bus()
            return
        try:
            action(_bus)
        except GLib.Error:
            close()
            raise
    except GLib.Error:
        _schedule_reconnect()
        raise


def call(bus_name, path, interface, method, args=None, reply='()'):
    return bus().call_sync(bus_name, path, interface, method, args,
                           GLib.VariantType(reply) if reply else None,
                           Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)


def owner_pid(bus_name):
    """The process that owns a connection on the accessibility bus; asks the bus daemon."""
    return call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                'GetConnectionUnixProcessID', GLib.Variant('(s)', (bus_name,)), '(u)').unpack()[0]


def process_exe(pid):
    """The executable name of a process, or None when it cannot be read."""
    try:
        return os.path.basename(os.readlink(f'/proc/{pid}/exe')).removesuffix(' (deleted)')
    except OSError:
        return None


def applications():
    """[(bus name, process id)] of the applications the registry lists, in its order.
    An application that leaves the bus while the list is read is left out."""
    found = []
    for bus_name, _path in call(REGISTRY, ROOT_PATH, ACCESSIBLE, 'GetChildren', reply='(a(so))').unpack()[0]:
        try:
            found.append((bus_name, owner_pid(bus_name)))
        except GLib.Error:
            continue
    return found


def application_of(pid):
    """The root Node of the application that process pid registered, or None."""
    for bus_name, owner in applications():
        if owner == pid:
            return Node(bus_name, ROOT_PATH)
    return None


def register_event(event_type):
    """Ask the registry to have applications send event_type, such as 'window:activate',
    on this connection and on every later one. A GLib.Error means the current connection
    does not have it yet; the registration is still made on the next connection."""
    if event_type not in _events:
        _events.append(event_type)
        _make(lambda connection: _register(connection, event_type))


def subscribe(interface, member, callback):
    """Call callback(sender, object path) for each AT-SPI event signal, such as
    ('org.a11y.atspi.Event.Window', 'Activate'), on this connection and on every later one.
    The callback runs in the main context that was the thread default when the connection
    opened."""
    subscription = (interface, member, callback)
    _subscriptions.append(subscription)
    _make(lambda connection: _subscribe(connection, *subscription))


class StateSet:
    """The states of one object, as GetState returns them: bit n of the words is state n."""

    def __init__(self, words):
        self.words = words

    def contains(self, state):
        word = state // 32
        return word < len(self.words) and bool(self.words[word] & (1 << (state % 32)))


class Node:
    """One accessible object, read with plain D-Bus calls to its own application. Each
    node reads its child list and interface list once; make a new Node to read them again."""

    def __init__(self, bus_name, path):
        self.bus_name, self.path = bus_name, path
        self._children = None
        self._interfaces = None

    def _call(self, interface, method, args=None, reply='()'):
        return call(self.bus_name, self.path, interface, method, args, reply)

    def _property(self, interface, name):
        return self._call('org.freedesktop.DBus.Properties', 'Get',
                          GLib.Variant('(ss)', (interface, name)), '(v)').unpack()[0]

    def _node(self, reference):
        bus_name, path = reference
        return None if path == NULL_PATH else Node(bus_name, path)

    def get_process_id(self):
        return owner_pid(self.bus_name)

    def get_name(self):
        return self._property(ACCESSIBLE, 'Name')

    def get_description(self):
        return self._property(ACCESSIBLE, 'Description')

    def get_attributes(self):
        return self._call(ACCESSIBLE, 'GetAttributes', reply='(a{ss})').unpack()[0]

    def get_interfaces(self):
        if self._interfaces is None:
            self._interfaces = set(self._call(ACCESSIBLE, 'GetInterfaces', reply='(as)').unpack()[0])
        return self._interfaces

    def get_role_name(self):
        return self._call(ACCESSIBLE, 'GetRoleName', reply='(s)').unpack()[0]

    def _child_refs(self):
        if self._children is None:
            self._children = self._call(ACCESSIBLE, 'GetChildren', reply='(a(so))').unpack()[0]
        return self._children

    def get_child_count(self):
        return len(self._child_refs())

    def get_child_at_index(self, index):
        return self._node(self._child_refs()[index])

    def get_index_in_parent(self):
        return self._call(ACCESSIBLE, 'GetIndexInParent', reply='(i)').unpack()[0]

    def get_relation_set(self):
        return self._call(ACCESSIBLE, 'GetRelationSet', reply=None).unpack()

    def get_state_set(self):
        return StateSet(self._call(ACCESSIBLE, 'GetState', reply='(au)').unpack()[0])

    def has_state(self, state):
        """Whether the object is in state, an AtspiStateType number such as STATE_ACTIVE."""
        return self.get_state_set().contains(state)

    def get_selected_child(self, index):
        return self._node(self._call(SELECTION, 'GetSelectedChild', GLib.Variant('(i)', (index,)),
                                     '((so))').unpack()[0])

    def get_text_iface(self):
        """This node when it implements Text, else None, as libatspi's get_text_iface."""
        return self if TEXT in self.get_interfaces() else None

    def get_text(self):
        return self._call(TEXT, 'GetText', GLib.Variant('(ii)', (0, -1)), '(s)').unpack()[0]

    def get_action_iface(self):
        """This node when it implements Action, else None, as libatspi's get_action_iface."""
        return self if ACTION in self.get_interfaces() else None

    def get_n_actions(self):
        return self._property(ACTION, 'NActions')

    def get_action_name(self, index):
        return self._call(ACTION, 'GetName', GLib.Variant('(i)', (index,)), '(s)').unpack()[0]

    def do_action(self, index):
        return self._call(ACTION, 'DoAction', GLib.Variant('(i)', (index,)), '(b)').unpack()[0]
