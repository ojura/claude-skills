"""Split a Code session's event stream into the transcript files Claude Code keeps in its
container: <projects>/<slug>/<session_id>.jsonl for the main thread and
<projects>/<slug>/<session_id>/subagents/agent-<agent_id>.jsonl (+ .meta.json) per subagent.

usage: python3 -I session_transcripts.py <dir>

Reads <dir>/session-events.jsonl (session_events.py) and writes under <dir>/container/, which
mirrors the container's absolute paths (<dir>/container/root/.claude/projects/...).

Taken from the events as they are: the order of lines, each line's type, message, uuid and
timestamp, the subagent's id, and these fields under their transcript names: requestId,
toolUseResult, thinkingDisplay, thinkingDurationMs, wireToolInputs, isApiErrorMessage,
refusedMessageId, error, isMeta. The events do not hold the rest, so it is derived:
parentUuid (below), sourceToolAssistantUUID, cwd and version (from the latest init event),
and the compaction boundary's compactMetadata (the event's compact_metadata with its keys
converted to camelCase). Fields the events do not hold and that cannot be derived
(gitBranch, userType, entrypoint, promptId, attachment lines, a fork's contextLength) are
left out. Payload fields with no transcript counterpart stay in session-events.jsonl only.

parentUuid. A tool result's parent is the line holding its tool call, a compaction
boundary's is null (its logicalParentUuid is copied from the event; it can name a line the
stream does not contain), and any other line's is the line before it. A user message that
arrives between a tool call and its result therefore stays a side branch off the call line,
which is what Claude Code does in local transcripts.

When <dir>/conversation.json is present, each main-thread line is assigned to the claude.ai
message it belongs to (by tool_use id, by text, a repeated text going to the current message
or the next one that has it, and by thinking.json), and each user line that is a claude.ai
message is checked against the claude.ai tree. If the nearest earlier line that belongs to a
claude.ai message belongs to a message outside this one's claude.ai ancestry, the lines in
between are an abandoned attempt, and the user line is linked to the last line of the
message it follows instead (or, when that message has no lines in the events, of its
nearest ancestor that has). claude.ai links a message re-sent after a refused, cancelled or
edited attempt to the point before the attempt, and local Claude Code transcripts do the
same after usage-limit replies, API errors and replaced messages, keeping the attempt as a
dead-end branch. A message that arrived during a running turn
(session_turns.py) is never relinked and is passed over in both walks: Claude Code folds it
into the running turn, while claude.ai gives it an empty reply of its own.

Measured on a local transcript, which has every line type, the rule without the claude.ai
step gives the recorded parent for 26,168 of 26,189 lines. Of the other 21, 9 are such
re-sent messages, and 12 are the three lines at each of 4 places where Claude Code wrote a
user message (once a scheduled-task fire) before the previous turn's turn_duration line and
linked it after that line. The events hold no turn_duration line or any other transcript
system line except compaction boundaries, so wherever the container's file has such lines,
the parents here differ from it. verify_transcripts.py checks the result.
"""
import sys, os, re, json, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from session_turns import TurnTracker

d = sys.argv[1]
RENAME = {"request_id": "requestId", "tool_use_result": "toolUseResult", "thinking_display": "thinkingDisplay",
          "thinking_duration_ms": "thinkingDurationMs", "wire_tool_inputs": "wireToolInputs",
          "is_api_error_message": "isApiErrorMessage", "refused_message_id": "refusedMessageId",
          "error": "error", "isMeta": "isMeta"}


def camel(o):
    if isinstance(o, dict):
        return {re.sub(r"_([a-z0-9])", lambda m: m.group(1).upper(), k): camel(v) for k, v in o.items()}
    if isinstance(o, list):
        return [camel(v) for v in o]
    return o


files = collections.defaultdict(list)       # agent id ("" for the main thread) -> transcript lines
tool_line = collections.defaultdict(dict)   # agent id -> tool_use id -> uuid of the line holding it
agent_calls = {}                            # tool_use id of a main-thread Agent call -> (line uuid, input)
started = {}                                # tool_use id -> task_started payload
first = {}                                  # agent id -> its first event's payload
env = {"cwd": None, "first_cwd": None, "version": None}
session_id = None

# The claude.ai conversation, when present, says which message a re-sent user message follows
# (see the docstring). Each main-thread line is assigned to the claude.ai message it belongs
# to through tool_use ids (the export adds the SendUserMessage calls), texts and the thinking
# matches in thinking.json.
cm = {}
if os.path.exists(os.path.join(d, "conversation.json")):
    cm = {m["uuid"]: m for m in json.load(open(os.path.join(d, "conversation.json")))["chat_messages"]}
tool_owner, text_owner, think_owner = {}, {}, {}
for m in sorted(cm.values(), key=lambda m: m["index"]):
    for b in m.get("content") or [] if m["sender"] == "assistant" else []:
        if b.get("type") == "tool_use":
            tool_owner[b.get("id")] = m["uuid"]
        elif b.get("type") == "text" and b.get("text"):
            text_owner.setdefault(b["text"], []).append(m["uuid"])   # the same text can recur
if cm and os.path.exists(os.path.join(d, "conversation.export.json")):
    for m in json.load(open(os.path.join(d, "conversation.export.json")))["chat_messages"]:
        for b in m.get("content") or []:
            if b.get("type") == "tool_use":
                tool_owner.setdefault(b.get("id"), m["uuid"])
if cm and os.path.exists(os.path.join(d, "thinking.json")):
    for key, v in json.load(open(os.path.join(d, "thinking.json"))).items():
        think_owner[v["sequence_num"]] = key.split(":")[0]
owner_of, parent_of, last_owned = {}, {}, {}   # line uuid -> message; line -> parent; message -> its last line
relinked = 0
current_owner = None   # the message the most recent assigned main-thread line belongs to
turns, mid_turn_msgs = TurnTracker(), set()   # claude.ai messages that arrived during a running turn


def pick_text(text):
    """A text that several claude.ai messages contain goes to the message whose lines it
    continues; otherwise to the earliest of them that comes after that message, since lines
    arrive in conversation order; otherwise to the last of them."""
    cands = text_owner.get(text) or []
    if not cands or current_owner in cands:
        return current_owner if cands else None
    here = cm[current_owner]["index"] if current_owner in cm else -1
    later = [u for u in cands if cm[u]["index"] > here]
    return later[0] if later else cands[-1]


for raw in open(os.path.join(d, "session-events.jsonl")):
    e = json.loads(raw)
    p = e.get("payload") or {}
    t, sub = e.get("event_type"), p.get("subtype")
    mid = turns.feed(e)
    if t == "system" and sub == "init":
        env["cwd"] = p.get("cwd") or env["cwd"]
        env["first_cwd"] = env["first_cwd"] or p.get("cwd")
        env["version"] = p.get("claude_code_version") or env["version"]
        continue
    if t == "system" and sub == "task_started" and p.get("tool_use_id"):
        started[p["tool_use_id"]] = p
        continue
    if not (t in ("assistant", "user") or (t == "system" and sub == "compact_boundary")):
        continue
    agent = p.get("agent_id") or ""
    session_id = session_id or p.get("session_id")
    first.setdefault(agent, p)
    lines = files[agent]
    prev = lines[-1]["uuid"] if lines else None
    if t == "system":
        line = {"parentUuid": None, "logicalParentUuid": p.get("logical_parent_uuid"), "isSidechain": bool(agent)}
        if agent:
            line["agentId"] = agent
        line.update({"type": "system", "subtype": "compact_boundary",
                     "compactMetadata": camel(p.get("compact_metadata") or {}),
                     "uuid": p.get("uuid") or e["event_id"], "timestamp": p.get("timestamp") or e["created_at"]})
    else:
        line = {"parentUuid": prev, "isSidechain": bool(agent)}
        if agent:
            line["agentId"] = agent
        msg = p.get("message")
        line.update({"type": t, "message": msg, "uuid": p.get("uuid") or e["event_id"],
                     "timestamp": p.get("timestamp") or e["created_at"]})
        for k, v in p.items():
            if k in RENAME and v is not None:
                line[RENAME[k]] = v
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if t == "assistant" and b.get("type") == "tool_use":
                tool_line[agent][b.get("id")] = line["uuid"]
                if not agent and b.get("name") in ("Agent", "Task"):
                    agent_calls[b.get("id")] = (line["uuid"], b.get("input") or {})
            if t == "user" and b.get("type") == "tool_result":
                src = tool_line[agent].get(b.get("tool_use_id"))
                if src:
                    line["parentUuid"] = src
                    line["sourceToolAssistantUUID"] = src
    if not agent and cm:
        msg_content = (line.get("message") or {}).get("content") if isinstance(line.get("message"), dict) else None
        owner = None
        for b in msg_content if isinstance(msg_content, list) else []:
            if isinstance(b, dict):
                bt = b.get("type")
                owner = (tool_owner.get(b.get("id")) if bt == "tool_use" else
                         pick_text(b.get("text")) if bt == "text" else
                         think_owner.get(int(e["sequence_num"])) if bt == "thinking" else
                         tool_owner.get(b.get("tool_use_id")) if bt == "tool_result" else None) or owner
        hm = p.get("bard_message_id") if t == "user" else None
        if hm in cm and mid:
            owner = hm                 # folded into the running turn: keep the line where it is
            mid_turn_msgs.add(hm)
        elif hm in cm:
            owner = hm
            # The message it follows, passing over messages that have no lines here and
            # messages that arrived mid-turn (with the empty replies claude.ai gave them).
            follows = cm[hm].get("parent_message_uuid")
            while follows in cm and (follows not in last_owned or follows in mid_turn_msgs):
                follows = cm[follows].get("parent_message_uuid")
            if follows in last_owned:
                # The nearest earlier line that belongs to a claude.ai message (other than one
                # that arrived mid-turn): if that is not the message this one follows, the
                # lines in between are an abandoned attempt.
                u = line["parentUuid"]
                while u is not None and (u not in owner_of or owner_of[u] in mid_turn_msgs):
                    u = parent_of.get(u)
                # Only a message outside this one's claude.ai ancestry can be an abandoned
                # attempt; a line of an ancestor is on this message's own branch.
                ancestors, a = set(), cm[hm].get("parent_message_uuid")
                while a in cm and a not in ancestors:
                    ancestors.add(a)
                    a = cm[a].get("parent_message_uuid")
                if u is not None and owner_of[u] not in ancestors:
                    line["parentUuid"] = last_owned[follows]
                    relinked += 1
        if owner:
            owner_of[line["uuid"]] = owner
            last_owned[owner] = line["uuid"]
            if not (hm in cm and mid):     # a folded message does not change the running reply
                current_owner = owner
        parent_of[line["uuid"]] = line["parentUuid"]
    line.update({"cwd": env["cwd"], "sessionId": p.get("session_id") or session_id, "version": env["version"]})
    lines.append(line)


def write_jsonl(path, lines):
    with open(path, "w") as f:
        for o in lines:
            f.write(json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n")


slug = re.sub(r"[^A-Za-z0-9]", "-", env["first_cwd"] or "/")
base = os.path.join(d, "container", "root", ".claude", "projects", slug)
subdir = os.path.join(base, session_id, "subagents")
os.makedirs(subdir, exist_ok=True)
write_jsonl(os.path.join(base, f"{session_id}.jsonl"), files[""])
print("main", os.path.join(base, f"{session_id}.jsonl"), len(files[""]), "lines")
for agent, lines in sorted(files.items()):
    if not agent:
        continue
    p0 = first[agent]
    call = p0.get("parent_tool_use_id")
    spawn_uuid, call_input = agent_calls.get(call, (None, {}))
    head = []
    if p0.get("subagent_type") == "fork":
        ref = {"type": "fork-context-ref", "agentId": agent, "parentSessionId": session_id}
        if spawn_uuid:
            ref["parentLastUuid"] = spawn_uuid   # the main-thread line holding the call that started it
        head.append(ref)
    write_jsonl(os.path.join(subdir, f"agent-{agent}.jsonl"), head + lines)
    meta = {"agentType": p0.get("subagent_type"), "isFork": p0.get("subagent_type") == "fork",
            "description": p0.get("task_description")}
    for k in ("name", "model"):
        if call_input.get(k):
            meta[k] = call_input[k]
    st = started.get(call) or {}
    if st.get("spawn_depth") is not None:
        meta["spawnDepth"] = st["spawn_depth"]
    with open(os.path.join(subdir, f"agent-{agent}.meta.json"), "w") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    print("agent", agent, len(lines), "lines", meta["agentType"], meta["description"])
print("relinked", relinked, "main-thread user lines to the claude.ai message they follow")
