"""Whether a claude.ai message reached a Code session between turns or while a turn was running.

A turn ends with a result event. A main-thread user event that carries a claude.ai message id
(bard_message_id) arrived mid-turn when an assistant event came after the last result event.
Claude Code folds such a message into the running turn instead of starting a turn for it,
while claude.ai records it as a message of its own, with an empty reply when the turn went on.
session_transcripts.py and verify_transcripts.py both use this definition.
"""


class TurnTracker:
    def __init__(self):
        self.open = False

    def feed(self, e):
        """Feed every event in stream order. Returns True (mid-turn) or False (between turns)
        for a main-thread user event that carries a claude.ai message id, otherwise None."""
        p = e.get("payload") or {}
        if p.get("agent_id"):
            return None
        t = e.get("event_type")
        if t == "assistant":
            self.open = True
        elif t == "result":
            self.open = False
        elif t == "user" and p.get("bard_message_id"):
            return self.open
        return None
