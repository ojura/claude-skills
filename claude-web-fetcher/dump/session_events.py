"""Download the Claude Code session behind a claude.ai conversation: <dir>/session.json and
every event of its stream to <dir>/session-events.jsonl, oldest first.

usage: python3 -I session_events.py <conversation_uuid> <dir>

Pages are kept in <dir>/session-events.jsonl.pages/ with the cursor, so an interrupted run
continues where it stopped; the folder is deleted once the stream is complete and gap-free,
so a later run downloads the stream again, with any newer events. A conversation without a
Code session exits with a message.
"""
import sys, os, json
sys.path.insert(0, os.path.expanduser("~/.claude/skills/claude-web-fetcher"))
from claude_web import ClaudeWeb

conv, d = sys.argv[1], sys.argv[2]
out = os.path.join(d, "session-events.jsonl")
pages_dir = out + ".pages"
os.makedirs(pages_dir, exist_ok=True)
state = os.path.join(pages_dir, "cursor.json")
cursor = json.load(open(state))["cursor"] if os.path.exists(state) else None
n = len([f for f in os.listdir(pages_dir) if f.startswith("page-")])
with ClaudeWeb() as c:
    s = c.conversation_session(conv)
    if s is None:
        sys.exit(f"conversation {conv} has no Code session")
    json.dump(c.get_session(s["id"]), open(os.path.join(d, "session.json"), "w"), indent=1, ensure_ascii=False)
    done = os.path.exists(state) and cursor is None
    while not done:
        r = c.code_session_events(s["id"], cursor=cursor)
        json.dump(r.get("data", []), open(os.path.join(pages_dir, f"page-{n:05d}.json"), "w"))
        n += 1
        cursor = r.get("next_cursor") or None
        json.dump({"cursor": cursor}, open(state, "w"))
        print("page", n, "cursor", cursor, flush=True)
        done = cursor is None or not r.get("data")
events = {}
for f in sorted(os.listdir(pages_dir)):
    if f.startswith("page-"):
        for e in json.load(open(os.path.join(pages_dir, f))):
            events[e["event_id"]] = e
with open(out, "w") as fh:
    for e in sorted(events.values(), key=lambda e: int(e["sequence_num"])):
        fh.write(json.dumps(e, ensure_ascii=False) + "\n")
seqs = sorted(int(e["sequence_num"]) for e in events.values())
print("session", s["id"], "events", len(events), "sequence", seqs[0], "to", seqs[-1],
      "gaps", seqs[-1] - seqs[0] + 1 - len(seqs))
if cursor is None and seqs[-1] - seqs[0] + 1 == len(seqs):
    import shutil
    shutil.rmtree(pages_dir)   # complete and gap-free: the JSONL holds everything the pages held
