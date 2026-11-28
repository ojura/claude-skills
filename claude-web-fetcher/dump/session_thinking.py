"""Match the thinking blocks of a claude.ai conversation to the same blocks in its Code
session's event stream, and write their text and signatures to <dir>/thinking.json.

usage: python3 -I session_thinking.py <dir>

<dir> holds conversation.json and session-events.jsonl (session_events.py), and optionally
conversation.export.json. Its SendUserMessage calls tell the live text blocks that are tool
calls in the events (export_join.sent_messages). The script prints the inputs used.

claude.ai returns the thinking blocks of a conversation whose tools run as Claude Code empty.
The session's events hold each block's signature and a text that is usually the block's
summary titles. Each main-thread assistant event holds one block. A run of thinking blocks in
a claude.ai message is matched to the run of thinking events just before the tool call or text
that follows it (or, at the end of a message, just after the one that precedes it), when the
counts agree. When the tool call or text occurs more than once in the events, the occurrence
whose thinking events are still unused and closest in time to the blocks is taken. Blocks left
over are matched by time (see below).

thinking.json maps thinking_key.make(message uuid, k), k counting the message's thinking
blocks from 0, to {"thinking", "signature", "sequence_num"} from the event, plus:
  matched_by "time" and seconds_apart   for a match by time;
  same_as_summaries                     when the event text is non-empty: whether its lines,
                                        without the closing "…", are the block's summaries;
  aborted, is_virtual                   copied from the event when it has them.
"""
import sys, os, collections, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json
import thinking_key
from export_join import sent_messages
from stream import read_events


def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


d = sys.argv[1]
convo = json.load(open(os.path.join(d, "conversation.json")))
ep = os.path.join(d, "conversation.export.json")
export = json.load(open(ep)) if os.path.exists(ep) else None
ex_by = {m["uuid"]: m for m in (export or {"chat_messages": []})["chat_messages"]}
print("inputs: conversation.json, session-events.jsonl, "
      + ("conversation.export.json" if export else "without conversation.export.json"))

# The main thread's assistant blocks, in event order: (type, anchor key, block, sequence, payload).
L = []
for e in read_events(os.path.join(d, "session-events.jsonl")):
    p = e.get("payload") or {}
    if p.get("agent_id") or p.get("parent_tool_use_id") or e.get("event_type") not in ("assistant", "user"):
        continue
    if e.get("event_type") == "user":
        # A user event ends a run of thinking blocks, so each run lies within one turn.
        L.append(("user", None, None, int(e["sequence_num"]), p))
        continue
    for b in (p.get("message") or {}).get("content") or []:
        t = b.get("type")
        key = b.get("id") if t == "tool_use" else b.get("text") if t == "text" else None
        L.append((t, key, b, int(e["sequence_num"]), p))
etime = {i: when(x[4].get("timestamp")) for i, x in enumerate(L) if x[0] == "thinking"}
pos = collections.defaultdict(list)
for i, (t, key, b, s, p) in enumerate(L):
    if key is not None:
        pos[(t, key)].append(i)


def anchor(b, sent):
    """The (type, key) of a tool call or text block, as the events hold it. A text block that
    was sent with SendUserMessage is the events' tool call, taken in export order."""
    t = b.get("type")
    if t == "tool_use":
        return ("tool_use", b.get("id"))
    if t == "text":
        txt = b.get("text") or ""
        if sent.get(txt):
            return ("tool_use", sent[txt].pop(0)[0].get("id"))
        return ("text", txt)
    return None


def run_before(j):
    i, out = j - 1, []
    while i >= 0 and L[i][0] == "thinking":
        out.append(i)
        i -= 1
    return out[::-1]


def run_after(j):
    i, out = j + 1, []
    while i < len(L) and L[i][0] == "thinking":
        out.append(i)
        i += 1
    return out


result, stats, used = {}, collections.Counter(), collections.Counter()


def entry(i, **extra):
    b, p = L[i][2], L[i][4]
    r = {"thinking": b.get("thinking") or "", "signature": b.get("signature"), "sequence_num": L[i][3]}
    for k in ("aborted", "is_virtual"):
        if p.get(k):
            r[k] = p[k]
    r.update(extra)
    return r


for m in convo["chat_messages"]:
    if m["sender"] != "assistant":
        continue
    sent = sent_messages(m, ex_by.get(m["uuid"]))
    blocks = [b for b in m.get("content") or [] if b.get("type") == "thinking"]
    runs, run, prev, k = [], [], None, 0
    for b in m.get("content") or []:
        if b.get("type") == "thinking":
            run.append(k)
            k += 1
            continue
        a = anchor(b, sent)
        if a is None:
            continue
        if run:
            runs.append((run, prev, a))
            run = []
        prev = a
    if run:
        runs.append((run, prev, None))
    for run, prev, nxt in runs:
        found = None
        for a, walk in ((nxt, run_before), (prev, run_after)):
            if a is None or a not in pos:
                continue
            cands = [c for c in (walk(j) for j in pos[a]) if len(c) == len(run) and not any(used[i] for i in c)]
            if len(pos[a]) > 1:
                stats["anchor found more than once in the events"] += 1
            if not cands:
                continue
            stops = [when(blocks[k].get("stop_timestamp")) for k in run]
            found = min(cands, key=lambda c: sum(abs(etime[i] - s) for i, s in zip(c, stops)
                                                 if etime.get(i) is not None and s is not None))
            break
        if found is None:
            stats["unmatched"] += len(run)
            continue
        for k, i in zip(run, found):
            used[i] += 1
            result[thinking_key.make(m["uuid"], k)] = entry(i)
            stats["matched, with text" if L[i][2].get("thinking") else "matched, empty in the events too"] += 1

# Blocks left without a match, such as a turn that holds only thinking, are paired with unused
# thinking events by time: the closest pairs whose event payload.timestamp lies within 5 s of the
# block's stop_timestamp are taken first. In a conversation with 2,747 thinking blocks, 2,699
# were matched by their tool call or text; for those, the event's timestamp came 0.041 s to
# 57.6 s before the block's stop_timestamp, with a median of 0.106 s, and 97 of them were more
# than 1 s apart and 32 more than 5 s. The 46 matches by time were at most 0.567 s apart.
open_blocks = []
for m in convo["chat_messages"]:
    k = 0
    for b in m.get("content") or []:
        if b.get("type") == "thinking":
            key = thinking_key.make(m["uuid"], k)
            if key not in result and b.get("stop_timestamp"):
                open_blocks.append((key, when(b["stop_timestamp"])))
            k += 1
free = [(i, etime[i]) for i, x in enumerate(L) if x[0] == "thinking" and not used[i] and etime.get(i)]
pairs = sorted((abs(t - u), key, i) for key, t in open_blocks for i, u in free if abs(t - u) <= 5)
taken_keys, taken_events = set(), set()
for delta, key, i in pairs:
    if key in taken_keys or i in taken_events:
        continue
    taken_keys.add(key)
    taken_events.add(i)
    used[i] += 1
    result[key] = entry(i, matched_by="time", seconds_apart=round(delta, 3))
    stats["unmatched"] -= 1
    stats["matched by time, with text" if L[i][2].get("thinking") else "matched by time, empty in the events too"] += 1

# The event's text is usually the block's summary titles, one per line, then "…".
for m in convo["chat_messages"]:
    k = 0
    for b in m.get("content") or []:
        if b.get("type") != "thinking":
            continue
        r = result.get(thinking_key.make(m["uuid"], k))
        k += 1
        if r and r["thinking"]:
            lines = [x for x in r["thinking"].split("\n") if x.strip() and x.strip() != "…"]
            r["same_as_summaries"] = lines == [x.get("summary", "") for x in b.get("summaries") or []]
            stats["event text equal to the summaries"] += r["same_as_summaries"]

stats["event thinking blocks matched twice"] = sum(1 for v in used.values() if v > 1)
stats["event thinking blocks not matched"] = sum(1 for i, x in enumerate(L) if x[0] == "thinking" and not used[i])
stats["matched events without a signature"] = sum(1 for r in result.values() if not r.get("signature"))
json.dump(result, open(os.path.join(d, "thinking.json"), "w"), ensure_ascii=False)
print(dict(stats))
