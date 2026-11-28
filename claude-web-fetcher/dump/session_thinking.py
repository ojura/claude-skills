"""Match the thinking blocks of a claude.ai conversation to the same blocks in its Code
session's event stream, and write their text and signatures to <dir>/thinking.json.

usage: python3 -I session_thinking.py <dir>

<dir> holds conversation.json, session-events.jsonl (session_events.py) and, optionally,
conversation.export.json, which says which live text blocks were SendUserMessage calls.
claude.ai returns thinking blocks empty; the session's events hold the signature and a text
that is usually the block's summary titles. Each main
thread assistant event holds one block. A run of thinking blocks in a claude.ai message is
matched to the run of thinking events just before the tool call or text that follows it
(or, at the end of a message, just after the one that precedes it), when the counts agree.
"""
import sys, os, json, collections

d = sys.argv[1]
convo = json.load(open(os.path.join(d, "conversation.json")))
ep = os.path.join(d, "conversation.export.json")
export = json.load(open(ep)) if os.path.exists(ep) else {"chat_messages": []}
ex_by = {m["uuid"]: m for m in export["chat_messages"]}

# The main thread's assistant blocks, in event order: (type, anchor key, block, sequence).
L = []
etime = {}   # index in L -> the event's payload.timestamp
for line in open(os.path.join(d, "session-events.jsonl")):
    e = json.loads(line)
    p = e.get("payload") or {}
    if p.get("agent_id") or p.get("parent_tool_use_id") or e.get("event_type") not in ("assistant", "user"):
        continue
    if e.get("event_type") == "user":
        # A user event ends a run of thinking blocks, so a run never spans two turns.
        L.append(("user", None, None, int(e["sequence_num"])))
        continue
    for b in (p.get("message") or {}).get("content") or []:
        t = b.get("type")
        key = b.get("id") if t == "tool_use" else b.get("text") if t == "text" else None
        L.append((t, key, b, int(e["sequence_num"])))
        etime[len(L) - 1] = p.get("timestamp")
pos = collections.defaultdict(list)
for i, (t, key, b, s) in enumerate(L):
    if key is not None:
        pos[(t, key)].append(i)


def sent_ids(m):
    """The export's SendUserMessage calls in this message: message text -> tool_use id."""
    out = {}
    for b in (ex_by.get(m["uuid"]) or {}).get("content") or []:
        if b.get("type") == "tool_use" and b.get("name") == "SendUserMessage":
            out[(b.get("input") or {}).get("message")] = b["id"]
    return out


def anchor(b, sent):
    t = b.get("type")
    if t == "tool_use":
        return ("tool_use", b.get("id"))
    if t == "text":
        txt = b.get("text") or ""
        return ("tool_use", sent[txt]) if txt in sent else ("text", txt)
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
for m in convo["chat_messages"]:
    if m["sender"] != "assistant":
        continue
    sent = sent_ids(m)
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
            if len(pos[a]) > 1:
                stats["anchor found more than once in the events"] += 1
            cand = walk(pos[a][0])
            if len(cand) == len(run):
                found = cand
                break
        if found is None:
            stats["unmatched"] += len(run)
            continue
        for k, i in zip(run, found):
            b = L[i][2]
            used[i] += 1
            result[f"{m['uuid']}:{k}"] = {"thinking": b.get("thinking") or "", "signature": b.get("signature"),
                                          "sequence_num": L[i][3]}
            stats["matched, with text" if b.get("thinking") else "matched, empty in the events too"] += 1

# Blocks without a usable anchor, such as a turn that holds only thinking, are paired with
# unused thinking events by time: an event's payload.timestamp falls within about a second
# of the block's stop_timestamp. The closest pairs within 5 seconds are taken first.
import datetime


def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


open_blocks = []
for m in convo["chat_messages"]:
    k = 0
    for b in m.get("content") or []:
        if b.get("type") == "thinking":
            if f"{m['uuid']}:{k}" not in result and b.get("stop_timestamp"):
                open_blocks.append((f"{m['uuid']}:{k}", when(b["stop_timestamp"])))
            k += 1
free = [(i, when(etime.get(i))) for i, x in enumerate(L) if x[0] == "thinking" and i not in used and etime.get(i)]
pairs = sorted((abs(t - u), key, i) for key, t in open_blocks for i, u in free if abs(t - u) <= 5)
taken_keys, taken_events = set(), set()
for delta, key, i in pairs:
    if key in taken_keys or i in taken_events:
        continue
    taken_keys.add(key)
    taken_events.add(i)
    used[i] += 1
    b = L[i][2]
    result[key] = {"thinking": b.get("thinking") or "", "signature": b.get("signature"),
                   "sequence_num": L[i][3], "matched_by": "time", "seconds_apart": round(delta, 3)}
    stats["unmatched"] -= 1
    stats["matched by time, with text" if b.get("thinking") else "matched by time, empty in the events too"] += 1

# The event's text is usually the block's summary titles, one per line, then "…"; the
# reasoning itself exists only encrypted in the signature. Record that once here.
for m in convo["chat_messages"]:
    k = 0
    for b in m.get("content") or []:
        if b.get("type") != "thinking":
            continue
        r = result.get(f"{m['uuid']}:{k}")
        k += 1
        if r and r["thinking"]:
            lines = [x for x in r["thinking"].split("\n") if x.strip() and x.strip() != "\u2026"]
            r["same_as_summaries"] = lines == [x.get("summary", "") for x in b.get("summaries") or []]
            stats["event text equal to the summaries"] += r["same_as_summaries"]

stats["event thinking blocks matched twice"] = sum(1 for v in used.values() if v > 1)
stats["event thinking blocks not matched"] = sum(1 for i, x in enumerate(L) if x[0] == "thinking" and i not in used)
json.dump(result, open(os.path.join(d, "thinking.json"), "w"), ensure_ascii=False)
print(dict(stats))
