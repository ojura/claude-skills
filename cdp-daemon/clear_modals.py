#!/usr/bin/env python3
"""Press Chrome's "Allow remote debugging?" and crash-recovery "Restore"
button(s) through Chrome's accessibility tree.

Uses Chrome's native accessibility tree to find recognized alert/dialog
containers and invoke their intended buttons. It skips renderer documents.

It reads the tree with plain D-Bus calls on the accessibility bus and contacts
only applications that run in a Chrome process. libatspi is not used: its
Atspi.get_desktop() asks every application on the desktop for its whole
accessibility cache (GetItems), and GNOME Shell 46 can crash with SIGSEGV
while it answers that request, which ends the whole graphical session. The
registry lists the applications and the bus daemon says which process owns
each; neither request reaches an application.
  - "Allow remote debugging?" -> "Allow" on consent-controlled CDP connections.
  - "Restore pages?" -> "Restore" after a Chrome crash.

Chrome exposes distinct Allow nodes for the same prompt; retain their traversal
order and attempt each intended control. A window's Restore button and web
content imitating these prompt titles do not qualify. Unsupported structures
are reported without falling back to a browser-wide button search.

Chrome requests window activation when it creates the consent dialog. This
presser invokes native actions without issuing a window-activation command.

Usage:
  clear_modals.py           single-shot scan (exits 0 immediately)
  clear_modals.py --wait    poll until a native button action call completes
                            (or 60s deadline)
The daemon no longer subprocesses this; it imports scan_and_press /
chrome_accessibility_health directly (in-process presser thread). The CLI
remains for manual/debug use.
"""
import os, sys, time
from gi.repository import Gio, GLib

REGISTRY = 'org.a11y.atspi.Registry'
ROOT_PATH = '/org/a11y/atspi/accessible/root'
NULL_PATH = '/org/a11y/atspi/null'
ACCESSIBLE = 'org.a11y.atspi.Accessible'
ACTION = 'org.a11y.atspi.Action'
# Applications that run in a process with this executable name are treated as Chrome.
CHROME_EXECUTABLE = 'chrome'
CALL_TIMEOUT_MS = 2000

_bus = None


def _a11y_bus():
    """The accessibility bus connection: AT_SPI_BUS_ADDRESS when set, else the
    address org.a11y.Bus gives on the session bus. Reused until close()."""
    global _bus
    if _bus is None or _bus.is_closed():
        address = os.environ.get('AT_SPI_BUS_ADDRESS')
        if not address:
            session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            address = session.call_sync('org.a11y.Bus', '/org/a11y/bus', 'org.a11y.Bus', 'GetAddress', None,
                                        GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS,
                                        None).unpack()[0]
        _bus = Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    return _bus


def close():
    """Close the accessibility bus connection; the next call opens a new one."""
    global _bus
    bus, _bus = _bus, None
    if bus is not None and not bus.is_closed():
        bus.close_sync(None)


def _call(bus_name, path, interface, method, args=None, reply='()'):
    return _a11y_bus().call_sync(bus_name, path, interface, method, args,
                                 GLib.VariantType(reply) if reply else None,
                                 Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)


def _process_exe(pid):
    """The executable name of a process, or None when it cannot be read."""
    try:
        return os.path.basename(os.readlink(f'/proc/{pid}/exe')).removesuffix(' (deleted)')
    except OSError:
        return None


def _owner_pid(bus_name):
    return _call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                 'GetConnectionUnixProcessID', GLib.Variant('(s)', (bus_name,)), '(u)').unpack()[0]


class Node:
    """One accessible object, read with plain D-Bus calls to its own application.

    The method names are libatspi's, for the subset the scan uses. Each node
    reads its child list once."""

    def __init__(self, bus_name, path):
        self.bus_name, self.path = bus_name, path
        self._children = None

    def _property(self, interface, name):
        return _call(self.bus_name, self.path, 'org.freedesktop.DBus.Properties', 'Get',
                     GLib.Variant('(ss)', (interface, name)), '(v)').unpack()[0]

    def get_name(self):
        return self._property(ACCESSIBLE, 'Name')

    def get_role_name(self):
        return _call(self.bus_name, self.path, ACCESSIBLE, 'GetRoleName', reply='(s)').unpack()[0]

    def _child_refs(self):
        if self._children is None:
            self._children = _call(self.bus_name, self.path, ACCESSIBLE, 'GetChildren',
                                   reply='(a(so))').unpack()[0]
        return self._children

    def get_child_count(self):
        return len(self._child_refs())

    def get_child_at_index(self, index):
        bus_name, path = self._child_refs()[index]
        return None if path == NULL_PATH else Node(bus_name, path)

    def get_relation_set(self):
        return _call(self.bus_name, self.path, ACCESSIBLE, 'GetRelationSet', reply=None).unpack()

    def get_action_iface(self):
        return self

    def get_n_actions(self):
        return self._property(ACTION, 'NActions')

    def get_action_name(self, index):
        return _call(self.bus_name, self.path, ACTION, 'GetName', GLib.Variant('(i)', (index,)), '(s)').unpack()[0]

    def do_action(self, index):
        return _call(self.bus_name, self.path, ACTION, 'DoAction', GLib.Variant('(i)', (index,)), '(b)').unpack()[0]


class Desktop:
    """The registry's applications that run in a Chrome process, in registry order."""

    def __init__(self, applications):
        self.applications = applications

    def get_child_count(self):
        return len(self.applications)

    def get_child_at_index(self, index):
        return self.applications[index]


def desktop():
    """List the applications that run in a Chrome process. Only the registry and
    the bus daemon are asked; the other applications are not contacted."""
    applications = []
    for bus_name, path in _call(REGISTRY, ROOT_PATH, ACCESSIBLE, 'GetChildren', reply='(a(so))').unpack()[0]:
        try:
            if _process_exe(_owner_pid(bus_name)) == CHROME_EXECUTABLE:
                applications.append(Node(bus_name, path))
        except GLib.Error:
            continue  # the application left the bus while the list was read
    return Desktop(applications)

# These are native Chrome prompt titles, not titles from rendered web pages.
PROMPTS = {
    'Allow remote debugging?': ('consent', 'Allow'),
    'Restore pages?': ('crash_recovery', 'Restore'),
}
BUTTON_NAMES = tuple(button for kind, button in PROMPTS.values())
PROMPT_ROLES = {'dialog', 'alert'}
DOCUMENT_ROLES = {
    'document', 'document web', 'document frame', 'document text',
    'document email', 'document presentation', 'document spreadsheet', 'web view',
}


def find_all(node, role_match, names, depth=0, max_depth=30, out=None, query_errors=None):
    if out is None: out = []
    if node is None or depth > max_depth: return out
    try:
        if node.get_role_name() in role_match and node.get_name() in names:
            out.append(node)
        for i in range(node.get_child_count()):
            try:
                find_all(node.get_child_at_index(i), role_match, names,
                         depth+1, max_depth, out, query_errors)
            except Exception:
                if query_errors is not None:
                    query_errors[0] += 1
    except Exception:
        if query_errors is not None:
            query_errors[0] += 1
    return out


def _report(reporter, event, **metadata):
    """Keep optional diagnostic failures from interrupting native actions."""
    if reporter is not None:
        try:
            reporter(event, **metadata)
        except Exception:
            pass


def press_button(btn, reporter=None, button='unknown', prompt_kind=None):
    """Invoke 'press'; return whether a native action call completed.

    Preserve the existing completed-call count. The diagnostic separately records
    Chrome's boolean result, which can be false even when the call completes.
    A completed call or accepted action does not establish that consent was granted.
    """
    action_started = False
    try:
        act = btn.get_action_iface()
        for j in range(act.get_n_actions()):
            if act.get_action_name(j) == 'press':
                _report(reporter, 'native_action_started', button=button, prompt_kind=prompt_kind)
                action_started = True
                result = act.do_action(j)
                _report(reporter, 'native_action_finished', button=button, prompt_kind=prompt_kind,
                        native_result=result if isinstance(result, bool) else None)
                return True
        _report(reporter, 'press_action_unavailable', button=button, prompt_kind=prompt_kind)
    except Exception as error:
        event = 'native_action_error' if action_started else 'accessibility_query_error'
        _report(reporter, event, button=button, prompt_kind=prompt_kind,
                error_type=type(error).__name__)
    return False


def find_prompt_buttons(node, report, counts, prompt=None, depth=0, max_depth=30):
    """Find intended native buttons without entering renderer documents.

    Traverse once so distinct Allow nodes retain their order. Buttons in
    unrecognized or conflicting dialog contexts are excluded. A nested native
    window starts a separate context.
    """
    found = []
    if node is None:
        return found
    if depth > max_depth:
        counts['depth_limited'] += 1
        report('prompt_structure_unavailable', reason='depth_limit')
        return found
    try:
        role = node.get_role_name()
        if role in DOCUMENT_ROLES:
            counts['document_subtrees_skipped'] += 1
            return found
        if role in ('frame', 'window') and prompt is not None:
            counts['unsupported_prompts'] += 1
            report('prompt_structure_unavailable', reason='nested_window')
            prompt = None
        if role in PROMPT_ROLES:
            selected = PROMPTS.get(node.get_name())
            if selected is None:
                counts['unsupported_prompts'] += 1
                report('prompt_structure_unavailable', reason='unrecognized_prompt')
                prompt = ('blocked', None)
            elif prompt is not None and prompt[0] == 'blocked':
                counts['unsupported_prompts'] += 1
                report('prompt_structure_unavailable', reason='unsupported_ancestor')
            elif prompt is not None and selected != prompt:
                counts['unsupported_prompts'] += 1
                report('prompt_structure_unavailable', reason='conflicting_prompts')
                prompt = ('ambiguous', None)
            else:
                prompt = selected
                counts['matched_prompts'] += 1
        if role in ('push button', 'button'):
            name = node.get_name()
            if name in BUTTON_NAMES:
                if prompt is not None and prompt[1] == name:
                    found.append((node, name, prompt[0]))
                else:
                    counts['excluded_buttons'] += 1
                    report('button_rejected', button=name, reason='outside_intended_prompt')
        for index in range(node.get_child_count()):
            try:
                found.extend(find_prompt_buttons(node.get_child_at_index(index), report,
                    counts, prompt, depth + 1, max_depth))
            except Exception as error:
                report('accessibility_query_error', error_type=type(error).__name__)
    except Exception as error:
        report('accessibility_query_error', error_type=type(error).__name__)
    return found


def scan_and_press(reporter=None):
    """Invoke buttons from recognized native Chrome prompts; count completed calls."""
    desk = desktop()
    completed = 0
    applications = 0
    matched = 0
    counts = dict.fromkeys(('query_errors', 'document_subtrees_skipped',
                           'unsupported_prompts', 'matched_prompts',
                           'excluded_buttons', 'depth_limited'), 0)

    def report(event, **metadata):
        if event == 'accessibility_query_error':
            counts['query_errors'] += 1
        _report(reporter, event, **metadata)

    for index in range(desk.get_child_count()):
        try:
            app = desk.get_child_at_index(index)
            if app and app.get_name() == 'Google Chrome':
                applications += 1
                # Chrome's Linux relation query activates platform accessibility;
                # name/role/child reads alone can leave native controls unavailable.
                # Query only the identified application root, never page content.
                try:
                    app.get_relation_set()
                except Exception as error:
                    report('accessibility_query_error', error_type=type(error).__name__)
                buttons = find_prompt_buttons(app, report, counts)
                matched += len(buttons)
                for btn, button, prompt_kind in buttons:
                    report('button_matched', button=button, prompt_kind=prompt_kind)
                    if press_button(btn, report, button, prompt_kind):
                        completed += 1
        except Exception as error:
            report('accessibility_query_error', error_type=type(error).__name__)
    report('scan_finished', chrome_applications=applications,
           matched_buttons=matched, completed_calls=completed, **counts)
    return completed


def chrome_accessibility_health():
    """Return whether Chrome and renderer-content roles are visible to AT-SPI.

    Browser controls and renderer content are observed separately. Chrome's
    consent and recovery dialogs are native controls; their availability is
    established by prompt scanning, not by renderer-content roles. Missing
    renderer roles can indicate disabled accessibility or an incomplete tree.
    The daemon records this observation and continues scanning.
    """
    RENDERER_ROLES = {'document web', 'document frame', 'document',
                      'web view', 'heading', 'paragraph', 'link',
                      'text container'}
    desk = desktop()
    found = False
    has_renderer = False
    def has_renderer_node(node, depth=0, max_depth=12):
        if node is None or depth > max_depth: return False
        try:
            if (node.get_role_name() or '') in RENDERER_ROLES: return True
            for i in range(node.get_child_count()):
                try:
                    if has_renderer_node(node.get_child_at_index(i), depth+1, max_depth): return True
                except Exception: pass
        except Exception: pass
        return False
    for i in range(desk.get_child_count()):
        try:
            app = desk.get_child_at_index(i)
            if app and app.get_name() == 'Google Chrome':
                found = True
                if has_renderer_node(app): has_renderer = True
        except Exception:
            pass
    return found, has_renderer


def main():
    wait_mode = '--wait' in sys.argv
    if not wait_mode:
        n = scan_and_press()
        print(f'completed {n} native action call(s)')
        return

    # Wait until a matching native action call completes. Chrome adds the Allow
    # dialog asynchronously after the upgrade request, so one startup scan can
    # miss it. Check accessibility after two seconds to report whether Chrome
    # and renderer-content roles are visible during this standalone invocation.
    # These observations do not determine whether a native prompt can appear.
    deadline = time.time() + 60
    health_deadline = time.time() + 2
    health_checked = False
    total = 0
    rounds = 0
    while time.time() < deadline:
        rounds += 1
        n = scan_and_press()
        total += n
        if total > 0:
            # Press one more round to catch any straggler dialogs that
            # might appear after the first press completes.
            time.sleep(0.5)
            extra = scan_and_press()
            total += extra
            print(f'completed {total} native action call(s) in {rounds} round(s)')
            return
        if not health_checked and time.time() > health_deadline:
            health_checked = True
            found, has_renderer = chrome_accessibility_health()
            if not found:
                print('AT-SPI did not report Chrome; continuing to wait for '
                      'native Allow/Restore prompts.')
            elif not has_renderer:
                print('AT-SPI exposes Chrome controls but did not expose '
                      'renderer content; continuing to wait for native '
                      'Allow/Restore prompts.')
        time.sleep(0.3)
    print(f'timeout (no Allow/Restore button found in {rounds} rounds)')
    sys.exit(1)


if __name__ == '__main__':
    main()
