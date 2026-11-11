#!/usr/bin/env python3
"""Open a tab in a given GNOME Terminal window and run a command in it.

usage: tab-in-window.py [--bus-name NAME] <window> <cwd> <argv...>

A `gnome-terminal --tab` call puts its tab in whichever terminal window was
last active. This asks gnome-terminal-server over D-Bus instead: CreateInstance
with the window-id option adds the tab to that window, and Exec starts the
command in it. The tab gets this script's environment, so run it under
env-of-claude.sh. <window> is a window number or a path from
`busctl --user tree org.gnome.Terminal`, such as /org/gnome/Terminal/window/5.
--bus-name names another terminal server, such as a test instance started with --app-id.

restore-receipt.py imports create_tab, which also opens a new window, adds a tab
to the window that holds a given screen, and starts the profile's shell.
"""
import os
import sys

from gi.repository import Gio, GLib

TERMINAL = 'org.gnome.Terminal'


def as_bytes(value):
    return value if isinstance(value, bytes) else value.encode()


def nul_terminated(value):
    return as_bytes(value) + b'\0'


def create_tab(bus, cwd, argv, *, window_id=None, window_from_screen=None, title=None, active=False,
               environ=None, bus_name=TERMINAL):
    """Create a tab and start argv in it; return the new screen's object path.

    Without window_id or window_from_screen the tab opens a new window. window_from_screen
    is the object path of a screen in the window the tab goes to; tabs are appended in
    call order. An empty argv starts the profile's shell, as a new tab does. environ None
    gives the tab the terminal server's own environment, the one every new tab starts from;
    otherwise environ is a mapping of bytes or str that replaces it.
    """
    options = {}
    if window_from_screen:
        options['window-from-screen'] = GLib.Variant('o', window_from_screen)
    elif window_id is not None:
        options['window-id'] = GLib.Variant('u', int(window_id))
        options['present-window'] = GLib.Variant('b', True)
    if title:
        options['title'] = GLib.Variant('s', title)
    if active:
        options['active'] = GLib.Variant('b', True)
    screen = bus.call_sync(bus_name, '/org/gnome/Terminal/Factory0', 'org.gnome.Terminal.Factory0',
                           'CreateInstance', GLib.Variant('(a{sv})', (options,)), GLib.VariantType('(o)'),
                           Gio.DBusCallFlags.NONE, -1, None).unpack()[0]
    exec_options = {'cwd': GLib.Variant('ay', nul_terminated(cwd))}
    if not argv:
        # gnome-terminal-server 3.52 crashes (a segfault in libgobject) on an Exec with an
        # empty argv unless the shell option is set, so a shell tab always sets it.
        exec_options['shell'] = GLib.Variant('b', True)
    if environ is not None:
        exec_options['environ'] = GLib.Variant('aay', [
            nul_terminated(as_bytes(k) + b'=' + as_bytes(v)) for k, v in environ.items()])
    bus.call_sync(bus_name, screen, 'org.gnome.Terminal.Terminal0', 'Exec',
                  GLib.Variant('(a{sv}aay)', (exec_options, [nul_terminated(a) for a in argv])),
                  None, Gio.DBusCallFlags.NONE, -1, None)
    return screen


def main():
    args, bus_name = sys.argv[1:], TERMINAL
    if args[:1] == ['--bus-name'] and len(args) > 1:
        bus_name, args = args[1], args[2:]
    if len(args) < 3:
        sys.exit(__doc__)
    window_id, cwd, argv = int(args[0].rstrip('/').rsplit('/', 1)[-1]), args[1], args[2:]
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    screen = create_tab(bus, cwd, argv, window_id=window_id, environ=dict(os.environb), bus_name=bus_name)
    print(f'started {argv[0]} in {screen}')


if __name__ == '__main__':
    main()
