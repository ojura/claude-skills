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
parentUuid (a tool result's parent is the line holding its tool call, a compaction
boundary's is null, every other line's is the line before it, which is how Claude Code
links 99.9% of the lines in a local transcript), sourceToolAssistantUUID, cwd and version
(from the latest init event), and the compaction boundary's compactMetadata (the event's
compact_metadata with its keys converted to camelCase). Fields the events do not hold and
that cannot be derived (gitBranch, userType, entrypoint, promptId, attachment lines, a
fork's contextLength) are left out. Payload fields with no transcript counterpart stay in
session-events.jsonl only.
"""
import sys, os, re, json, collections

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


for raw in open(os.path.join(d, "session-events.jsonl")):
    e = json.loads(raw)
    p = e.get("payload") or {}
    t, sub = e.get("event_type"), p.get("subtype")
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
