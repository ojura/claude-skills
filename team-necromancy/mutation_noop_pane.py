"""Check that regressions in the pane a no-op registers fail their tests."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe  # noqa: E402


CASES = [
    (
        "noop-registers-the-pane-it-runs-in",
        '        if not report:\n            # The no-op\'s own message already says where the member runs.\n',
        '        if False:\n            # The no-op\'s own message already says where the member runs.\n',
    ),
    (
        "noop-registers-the-pane-it-runs-in",
        '                 if socket is None or record["placement"].seat.socket == socket), None)\n',
        '                 if True), None)\n',
    ),
    (
        "noop-registers-the-pane-it-runs-in",
        '    if seated:\n        return None, None, ""\n',
        '    if False:\n        return None, None, ""\n',
    ),
    (
        "noop-registers-the-pane-it-runs-in",
        '                socket or (destination.socket if destination else None))\n',
        '                socket)\n',
    ),
]


if __name__ == "__main__":
    probe.expect(CASES, live=False, jobs=1, timeout=300)
