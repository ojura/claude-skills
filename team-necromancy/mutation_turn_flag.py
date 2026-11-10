"""Check that each way of misusing isActive, Claude Code's turn flag, fails the tests that describe it."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe  # noqa: E402


CASES = [
    (
        # a launch claims a turn again, as the tool did when it wrote isActive from liveness
        "launch-leaves-the-turn-flag-to-the-process",
        '                    member.update({"tmuxPaneId": pane or "", "backendType": "tmux"})\n',
        '                    member.update({"tmuxPaneId": pane or "", "backendType": "tmux",'
        ' "isActive": True})\n',
        {
            "pre-start-write-clears-a-turn-flag-left-true":
                "a record before the start then writes the flag true and clears it, so a "
                "missing flag ends false",
            "roster-add-missing-member": "the member a record adds then carries isActive",
            "member-redirect-updates-roster-inbox-and-stamp":
                "the destination row of a move then claims a turn",
        },
    ),
    (
        "pre-start-write-clears-a-turn-flag-left-true",
        '                action = ("write" if matches and self._clear_turn_flag(matches[0])\n'
        '                          else "none")\n',
        '                action = "none"\n',
    ),
    (
        "pre-start-write-clears-a-turn-flag-left-true",
        '                    if before_start:\n'
        '                        self._clear_turn_flag(member)\n',
        '                    if False:\n'
        '                        self._clear_turn_flag(member)\n',
    ),
    (
        "launch-leaves-the-turn-flag-to-the-process",
        '                    if before_start:\n'
        '                        self._clear_turn_flag(member)\n',
        '                    if True:\n'
        '                        self._clear_turn_flag(member)\n',
    ),
    (
        # the move still writes the source roster, but leaves the flag true
        "member-redirect-updates-roster-inbox-and-stamp",
        '                            and self._clear_turn_flag(source_member)):\n',
        '                            and source_member.get("isActive")):\n',
        {
            "membership-cross-team-modes-are-distinct":
                "its cross-team move also checks that the source row's flag ends false",
        },
    ),
]


if __name__ == "__main__":
    probe.expect(CASES, timeout=300)
