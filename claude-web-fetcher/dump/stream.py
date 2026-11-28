"""Reading a Code session's event stream (session-events.jsonl, written by session_events.py).

Each line is one event as /v1/code/sessions/{id}/events returns it: event_id, event_type,
sequence_num (a string), created_at, source and payload. A transcript line's uuid is the
payload's uuid; an event without one is identified by its event_id.
"""
import json


def read_events(path):
    """Yield the events of a session-events.jsonl file in file order (oldest first)."""
    with open(path) as f:
        for raw in f:
            if raw.strip():
                yield json.loads(raw)


def event_uuid(e):
    return (e.get("payload") or {}).get("uuid") or e["event_id"]
