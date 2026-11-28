"""The key thinking.json uses for one thinking block of the claude.ai conversation.

A key is the claude.ai message uuid and the block's position among that message's thinking
blocks (0 for the first), joined by ":". session_thinking.py writes the keys; the renderer,
the checkers and the transcript splitter read them.
"""


def make(message_uuid, k):
    return f"{message_uuid}:{k}"


def parse(key):
    """Return (message_uuid, k) for a key made by make()."""
    message_uuid, k = key.rsplit(":", 1)
    return message_uuid, int(k)
