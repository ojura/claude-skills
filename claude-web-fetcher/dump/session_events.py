"""Download the Claude Code session behind a claude.ai conversation into <dir>: session.json,
every event of the session's stream as session-events.jsonl (oldest first), and the transcript
lines the server returns from teleport-events as teleport-events.jsonl.

usage: python3 -I session_events.py <conversation_uuid> <dir>

/v1/code/sessions/{id}/events returns pages newest first. Each page is kept in
<dir>/session-events.jsonl.pages/, and state.json there holds the cursor of the next older
page, so an interrupted run continues where it stopped. Every run first reads from the newest
event back until it reaches an event it already holds, so events added since an earlier run are
included. When session-events.jsonl exists and the pages folder does not, the events in the file
count as held, and only newer events are fetched.

The stream is complete when the oldest page has been read and the sequence numbers run from 1
to the newest without a gap. Then session-events.jsonl is written and the pages folder is
deleted. Otherwise the file is written with the events held, the missing sequence numbers are
printed, the pages stay, and the next run reads the whole stream again.

teleport-events.jsonl holds the rows of GET /v1/code/sessions/{id}/teleport-events as the
server returns them: the main transcript from its last compaction, then each subagent's
transcript (rows with session_agent_id). It is fetched again on every run.

For a conversation that does not have a Code session, the script exits with a message.
"""
import sys
import os
import json
import shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout
import stream

sys.path.insert(0, layout.SKILL_DIR)
from claude_web import ClaudeWeb

conv, d = sys.argv[1], sys.argv[2]
out = os.path.join(d, "session-events.jsonl")
pages_dir = out + ".pages"
state_path = os.path.join(pages_dir, "state.json")
held = {}
if os.path.exists(out) and not os.path.exists(pages_dir):
    for e in stream.read_events(out):
        held[e["event_id"]] = e
    state = {"older_cursor": None, "older_done": True}
    print("events already in", out, len(held), flush=True)
else:
    os.makedirs(pages_dir, exist_ok=True)
    for f in sorted(os.listdir(pages_dir)):
        if f.startswith("page-"):
            for e in json.load(open(os.path.join(pages_dir, f))):
                held[e["event_id"]] = e
    state = json.load(open(state_path)) if os.path.exists(state_path) else {"older_cursor": None, "older_done": False}


def save_state():
    if os.path.exists(pages_dir):
        with open(state_path, "w") as f:
            json.dump(state, f)


def read_pages(c, sid, cursor, stop_at_held, older):
    """Read pages from cursor (None: the newest) toward older events. Stops at the stream's end,
    or, with stop_at_held, at a page holding an event read before. With older, records the
    cursor of the next page in the state after each page."""
    while True:
        r = c.code_session_events(sid, cursor=cursor)
        data = r.get("data") or []
        seen = any(e["event_id"] in held for e in data)
        if os.path.exists(pages_dir):
            n = len([f for f in os.listdir(pages_dir) if f.startswith("page-")])
            with open(os.path.join(pages_dir, f"page-{n:05d}.json"), "w") as f:
                json.dump(data, f)
        for e in data:
            held[e["event_id"]] = e
        cursor = r.get("next_cursor") or None
        if older:
            state["older_cursor"] = cursor
            state["older_done"] = cursor is None or not data
            save_state()
        print("page of", len(data), "events, held", len(held), flush=True)
        if cursor is None or not data:
            return True
        if stop_at_held and seen:
            return False


def write_atomic(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for x in rows:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


with ClaudeWeb() as c:
    s = c.conversation_session(conv)
    if s is None:
        sys.exit(f"conversation {conv} does not have a Code session")
    sid = s["id"]
    with open(os.path.join(d, "session.json"), "w") as f:
        json.dump(c.get_session(sid), f, indent=1, ensure_ascii=False)
    if not held:
        read_pages(c, sid, None, stop_at_held=False, older=True)
    else:
        if read_pages(c, sid, None, stop_at_held=True, older=False):
            state["older_done"] = True             # the newest pages reached the stream's start
            save_state()
        if not state["older_done"]:
            read_pages(c, sid, state["older_cursor"], stop_at_held=False, older=True)

    rows = []
    for extra in ({}, {"subagents": True}):
        cursor = None
        while True:
            r = c.code_session_teleport_events(sid, cursor=cursor, **extra)
            rows += r.get("data") or []
            cursor = r.get("next_cursor")
            if not cursor or not r.get("data"):
                break
    write_atomic(os.path.join(d, "teleport-events.jsonl"), rows)
    print("teleport-events rows", len(rows), "of which subagents'",
          sum(1 for x in rows if x.get("session_agent_id")), flush=True)

events = sorted(held.values(), key=lambda e: int(e["sequence_num"]))
write_atomic(out, events)
seqs = {int(e["sequence_num"]) for e in events}
top = max(seqs) if seqs else 0
missing = [n for n in range(1, top + 1) if n not in seqs]
print("session", sid, "events", len(events), "sequence 1 to", top, "missing", len(missing))
if missing:
    runs, start = [], missing[0]
    for a, b in zip(missing, missing[1:] + [None]):
        if b != a + 1:
            runs.append(f"{start}" if start == a else f"{start}-{a}")
            if b is not None:
                start = b
    print("missing sequence numbers:", ", ".join(runs))
    os.makedirs(pages_dir, exist_ok=True)
    state = {"older_cursor": None, "older_done": False}   # the next run reads the whole stream again
    save_state()
elif state["older_done"] and os.path.exists(pages_dir):
    shutil.rmtree(pages_dir)
