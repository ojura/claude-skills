"""Check the transcript files session_transcripts.py wrote against the event stream and, when
present, the claude.ai conversation.

usage: python3 -I verify_transcripts.py <dir>

Reports: transcript events written once, missing or duplicated; lines in the wrong file;
messages that differ from their event; parent links that do not resolve within the file;
and, for each claude.ai user message in the main thread, whether the nearest user message on
its chain that started a turn is the one claude.ai puts above it. Messages that arrived
during a running turn are skipped on both sides, since Claude Code folds them into that turn.
"""
import sys, os, json, glob, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from session_turns import TurnTracker

d = sys.argv[1]
ev = {}
for raw in open(os.path.join(d, "session-events.jsonl")):
    e = json.loads(raw)
    p = e["payload"]
    if e["event_type"] in ("assistant", "user") or p.get("subtype") == "compact_boundary":
        ev[p.get("uuid") or e["event_id"]] = (p.get("agent_id") or "", p.get("message"), p.get("bard_message_id"))
root = os.path.join(d, "container", "root", ".claude", "projects")
main_files = glob.glob(os.path.join(root, "*", "*.jsonl"))
c, seen = collections.Counter(), collections.Counter()
main_lines = []
for f in main_files + glob.glob(os.path.join(root, "*", "*", "subagents", "*.jsonl")):
    lines = [json.loads(l) for l in open(f)]
    if f in main_files:
        main_lines = lines
    uu = {o["uuid"] for o in lines if "uuid" in o}
    for o in lines:
        if "uuid" not in o:
            c["reference lines"] += 1
            continue
        seen[o["uuid"]] += 1
        agent, msg, _ = ev.get(o["uuid"], (None, None, None))
        if agent is None:
            c["LINE NOT FROM AN EVENT"] += 1
            continue
        if agent != (o.get("agentId") or ""):
            c["LINE IN THE WRONG FILE"] += 1
        if o["type"] != "system" and o.get("message") != msg:
            c["MESSAGE DIFFERS FROM ITS EVENT"] += 1
        par = o.get("parentUuid")
        c["parent null" if par is None else "parent in the same file" if par in uu else "PARENT NOT IN THE FILE"] += 1
conv = os.path.join(d, "conversation.json")
if os.path.exists(conv) and main_lines:
    # A message that arrived during a running turn (session_turns.py) does not start a turn.
    mid_turn, turns = {}, TurnTracker()
    for raw in open(os.path.join(d, "session-events.jsonl")):
        e = json.loads(raw)
        m = turns.feed(e)
        if m is not None:
            mid_turn[e["payload"].get("uuid")] = m
    cm = {m["uuid"]: m for m in json.load(open(conv))["chat_messages"]}
    # A compaction boundary has no parent; its logicalParentUuid is the line before it.
    par = {o["uuid"]: o.get("parentUuid") or o.get("logicalParentUuid") for o in main_lines if "uuid" in o}
    human_of = {u: ev[u][2] for u in par if u in ev and ev[u][2] in cm}
    line_of = {h: u for u, h in human_of.items()}
    # A boundary whose logical parent is a line the event stream does not contain (the
    # container's file has lines the stream lacks) cannot be followed; the walk continues at
    # the line before the boundary in file order, and the result is counted separately.
    order = [o["uuid"] for o in main_lines if "uuid" in o]
    before = {order[i]: order[i - 1] for i in range(1, len(order))}
    gap = {o["uuid"] for o in main_lines if o.get("subtype") == "compact_boundary" and o.get("logicalParentUuid") not in par}
    c["compaction boundaries whose logical parent is not in the event stream"] = len(gap)
    starts_turn = lambda h: h in line_of and not mid_turn.get(line_of[h])
    for u, hm in human_of.items():
        follows = cm[hm].get("parent_message_uuid")
        if follows not in cm:
            c["claude.ai: first message"] += 1
            continue
        want = follows    # the nearest message above that started a turn
        while want in cm and not (cm[want]["sender"] == "human" and starts_turn(want)):
            want = cm[want].get("parent_message_uuid")
        if want not in cm:
            c["claude.ai: follows a message whose line has no claude.ai id in the events"] += 1
            continue
        x, gapped = par[u], False
        while x is not None and not (x in human_of and starts_turn(human_of[x])):
            if x in gap:
                gapped = True
                x = before.get(x)
            else:
                x = par.get(x)
        note = ", across a boundary continued at the line before it" if gapped else ""
        c[("claude.ai: chain reaches the file start" if x is None else
           "claude.ai: chain reaches the message it follows" if human_of[x] == want else
           "CLAUDE.AI: CHAIN REACHES ANOTHER MESSAGE") + note] += 1
    c["claude.ai: messages that arrived during a running turn"] = sum(1 for v in mid_turn.values() if v)
for k, v in sorted(c.items()):
    print(f"{v:7d}  {k}")
print(f"transcript events: {len(ev)}, written once: {sum(1 for u in ev if seen[u] == 1)}, "
      f"missing: {sum(1 for u in ev if not seen[u])}, written more than once: {sum(1 for v in seen.values() if v > 1)}")
