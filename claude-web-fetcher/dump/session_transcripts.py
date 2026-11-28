"""Rebuild the transcript files Claude Code keeps in a Code session's container from the
session's records: the main thread's <session_id>.jsonl, and for each subagent
<session_id>/subagents/agent-<agent_id>.jsonl with agent-<agent_id>.meta.json, all under the
container's projects directory (layout.py holds the paths).

usage: python3 -I session_transcripts.py <dir>

<dir> holds session-events.jsonl and, when session_events.py could fetch it,
teleport-events.jsonl (layout.recorded_lines). The files are written under <dir>/container/;
the paths below it are the container's absolute paths. The script prints how many lines came
from where.

Recorded lines
--------------
GET /v1/code/sessions/{id}/teleport-events returns lines as Claude Code wrote them in the
container, with their own parentUuid. For the main thread these are the lines from the last
compaction on: the lines that compaction preserved, its boundary and every later line. For a
subagent that never compacted they are the whole transcript, from its prompt line; for one
that compacted, the lines from its last compaction on. The recorded lines are written exactly
as returned. They replace the lines made from the events from the first line the two share,
or, when the recorded lines start the transcript, the whole file. The server returns them
without cwd, version, gitBranch, userType and entrypoint. A line made from an event that the
recorded lines lack is written after them. Recorded lines that do not share a line with the
events are written after the lines made from the events: the stream lacks the user and assistant
events of an agent that was resumed after the session's container was replaced, so such an
agent's file has a gap between the two parts.

Every line before the recorded ones is made from session-events.jsonl as described below.

Order and placement (main thread)
---------------------------------
The server numbers events as they arrive, and the worker uploads its lines in batches, so a
message sent from claude.ai can be numbered before lines the worker wrote earlier. The worker's
own lines therefore keep their sequence order. Each message sent from a client (an event with
received_at) is placed just before the first init or status event that lists its uuid in
user_message_uuids, because the worker took the message there:
  - a message that an init lists opened a turn, and is a user line;
  - a message that only status events list arrived while a turn was running, and is the
    queued_command attachment the container writes for it;
  - a message that is not listed by an init or status event goes before the first line the
    worker wrote after it received the message (received_at), passing over queued task
    notifications and agent messages, whose timestamps are the time they were queued. In the
    session measured below, one event is placed this way.
A message the worker queued itself (a task notification or an agent's message: a user event
with isReplay and an origin) is a user line when it opens a turn: it follows an init whose
user_message_uuids is empty, and that init follows a result. Otherwise it is a queued_command
attachment. A user event with isReplay but without an origin (the output of a local command
such as /model) is a user line. A message recalled with cancel_async_message, answered
cancelled: true, is not a line: the worker never took it.

Links
-----
A tool result's parent is the line holding its tool call. A compaction boundary's parent is
null and its logicalParentUuid comes from the event. Every other line's parent is the line
written before it. At each rewind_conversation response, the next line's parent becomes the
parent of the rewound message: Claude Code links a message that is re-sent or edited after an
abandoned attempt this way.

Against one session's records (63,513 events, 30 rewinds, 342 recorded main lines), these
rules agree with the precedingAssistantUuid of all 30 rewind responses, both for the rewound
message and for the next message sent. Over the recorded main lines they give the same 292
lines from events, in the same order, the same kind (user line or queued attachment) for each,
and the same nearest common ancestor for every one of them.

Fields of lines made from events
--------------------------------
Taken from the event: type, message, uuid, and these payload fields under the name local
transcripts use: requestId, toolUseResult, thinkingDisplay, thinkingDurationMs, wireToolInputs,
wireIngestContext, isApiErrorMessage, error, apiError, apiErrorStatus, apiErrorParams,
apiErrorType, refusedMessageId, isVirtual, origin and isMeta. isSynthetic becomes isMeta,
except on a compaction summary: it gets isCompactSummary and isVisibleInTranscriptOnly, as the
recorded summary has them. A summary is the first synthetic user message after a main-thread
boundary, or a subagent's synthetic user message whose text starts as a summary does.

Derived: parentUuid and sourceToolAssistantUUID (above); sessionId (the session_id of the init
and transcript events); cwd and version (from the latest init event before the line, the first
init's for lines before it); clientPlatform from client_platform and sentAtMs from the payload
timestamp on a client message's user line; and on the user line of a message the user wrote (a
client message without isMeta and isSynthetic; one of them has an empty bard_message_id),
origin {"kind": "human"}, turnOrigin "human" and, unless its text is a slash command,
promptSource "sdk". The recorded lines of such messages hold origin, turnOrigin and sentAtMs in
6 of 6, and promptSource in 5 of 6; the sixth is a slash command.

Timestamps: a worker line's comes from its payload. A time taken from the server (received_at,
created_at) is rounded to the millisecond, the form Claude Code writes
(2026-11-27T11:17:27.100Z). A client message's user line uses received_at, the worker's receipt
(the recorded timestamp was within 21 ms of it for 6 of 6 such lines), and its queued
attachment uses created_at (the recorded one was 36 to 43 ms later for 4 of 4). Boundary,
informational and refusal events lack a payload timestamp, so their lines use created_at (the
one recorded boundary is 0.11 s earlier).

Left in session-events.jsonl only, because transcript lines do not have a field for them:
aborted,
client_composed, disallowed_tools, emitted_at_ms, file_attachments, files_in_person, isReplay,
live_index, live_turn_id, local_command_outcome, local_command_source,
narration_block_indexes, parent_tool_use_id, priority, refusal_retry,
requeue_if_interrupted_within_ms, resume_reason, server_received_wall_ms, shouldQuery,
subagent_type, task_description, text_not_typed, tool_result_meta, tool_use_meta,
trace_context, user_message_uuid, user_message_uuids and the bard_* fields.

Not in the events, so left out of lines made from them: gitBranch, userType, entrypoint, slug,
promptId, turnPromptId, permissionMode, and the fields recorded
lines add such as perTurnEffort, madeBy, effort, advisorModel, requestedModel,
serverClassifierRequest, serverClassifierContext, permissionDecision, sandboxed, denyLists and
toolInputStreamMs.

Known differences from the container in lines made from events:
  - An assistant event holds the message as first streamed: stop_reason null and the usage of
    the first chunk, without the final usage fields and resumable. In the recorded range this
    is so for 175 of 177 main-thread and 4,467 of 4,470 subagent assistant messages.
  - The container stores some synthetic text-only user messages as a string where the event
    has a list of text blocks (27 of the 29 single-block ones in the recorded range).
  - Subagent lines: every assistant event has request_id, while 481 of 4,470 recorded subagent
    assistant lines have requestId; the recorded lines have wireToolInputs (2,762) and
    thinkingDurationMs (1,602) where those events lack them, and lack toolUseResult where
    708 subagent user events have it.
  - A boundary's compactMetadata is the event's compact_metadata with its keys in camelCase;
    the recorded one also has denyLists, preCompactOrganizations, preCompactTaskList and
    runningTurnPrompt.

Lines made without an event
---------------------------
Their uuid is made with uuid5 from the event they stand for.
  - queued_command attachments (above): type, prompt (the event's message content),
    source_uuid (the event's uuid), commandMode ("task-notification" for a task notification,
    otherwise "prompt"), origin, timestamp, humanTurn for a claude.ai message and isMeta for a
    synthetic one. delivery_id, rowSource, runId, usage, reminderId and rendered are not in
    the events.
  - A non-fork subagent's prompt line, the first line of its file: a user line holding the
    Agent call's input.prompt (or the task_started event's prompt). Its timestamp is the
    task_started event's created_at; the recorded prompt lines are 0.15 to 0.56 s earlier
    (5 of 5) and have the same text.
  - A subagent's compaction boundary, placed before each subagent compaction summary: the
    stream does not record a subagent's boundary, so its compactMetadata is unknown and its
    timestamp is the summary's.
  - A fork's fork-context-ref line, whose parentLastUuid is the parent of the first line of
    the API message holding the Agent call. Of 170 local forks checked, 160 follow that rule;
    in the other 10 the reference skips one attachment line, a kind of line the events do not
    hold. contextLength is not in the events.
  - The meta file: agentType, isFork (only for a fork, as local files write it), description,
    toolUseId, spawnDepth, and model and name from the Agent call's input.

Lines the container has that the events lack, so only recorded lines contain them: attachment
lines other than queued messages (session_context, date, deferred_tools_delta,
total_tokens_reminder and others), stop_hook_summary system lines (the events have Stop
hook_started and hook_response events with other fields), the user line holding a skill's
text after a slash command, the user line of a task notification that opens a turn (a
task_notification system event records it, without the line's text), a subagent's queued
messages, a fork's first two lines (a copy of the Agent call and the fork instructions), and
the events of an agent resumed after the container was replaced.

Not determinable from the records: whether a message listed second by an init is a user line or
an attachment (it is written as a user line); which origin and turnOrigin, if any, the line of
a message composed by the claude.ai client holds (isMeta and isSynthetic, shouldQuery false; no
such message is in the recorded range, and their lines are written without both); whether the
container wrote lines for queued_notification events (scheduled task fires; they are not
written); whether the container's informational and refusal lines have the events' uuids, and
whether a user event with isReplay but without an origin is a user line, since all such events
come before the recorded range.
"""
import sys
import os
import json
import uuid
import datetime
import collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout
import stream

# Payload fields written under the name local transcripts use for them.
RENAME = {"request_id": "requestId", "tool_use_result": "toolUseResult",
          "thinking_display": "thinkingDisplay", "thinking_duration_ms": "thinkingDurationMs",
          "wire_tool_inputs": "wireToolInputs", "wire_ingest_context": "wireIngestContext",
          "is_api_error_message": "isApiErrorMessage", "error": "error", "api_error": "apiError",
          "api_error_status": "apiErrorStatus", "api_error_params": "apiErrorParams",
          "api_error_type": "apiErrorType", "refused_message_id": "refusedMessageId",
          "is_virtual": "isVirtual", "origin": "origin", "isMeta": "isMeta"}
# model_refusal_no_fallback payload fields, under the names local refusal lines use.
REFUSAL_FIELDS = {"content": "content", "original_model": "originalModel", "request_id": "requestId",
                  "api_refusal_category": "apiRefusalCategory",
                  "api_refusal_explanation": "apiRefusalExplanation",
                  "refused_user_message_uuid": "refusedUserMessageUuid"}
SUMMARY_PREFIXES = ("This session is being continued from a previous conversation",
                    "<artifact-content-authored-by-others/>\nThe summarized conversation")
NS = uuid.uuid5(uuid.NAMESPACE_URL, "claude-web-fetcher/dump/session_transcripts.py")
made = set()


def made_uuid(kind, source):
    """The uuid of a line that is not an event of the stream, made from the event it stands for."""
    u = str(uuid.uuid5(NS, f"{kind}|{source}"))
    made.add(u)
    return u


def camel(o):
    if isinstance(o, dict):
        return {k.split("_")[0] + "".join(w[:1].upper() + w[1:] for w in k.split("_")[1:]): camel(v)
                for k, v in o.items()}
    if isinstance(o, list):
        return [camel(v) for v in o]
    return o


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def epoch_ms(ts):
    return round(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


def ms_iso(ts):
    """A server time such as 2026-11-26T14:57:55.758084Z in the form Claude Code writes,
    rounded to the millisecond: 2026-11-26T14:57:55.758Z."""
    t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")) + datetime.timedelta(microseconds=500)
    return t.strftime("%Y-%m-%dT%H:%M:%S") + f".{t.microsecond // 1000:03d}Z"


def seconds(ts):
    return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def source_of(line):
    """The event a line stands for: an attachment's source_uuid, otherwise its own uuid."""
    return (line.get("attachment") or {}).get("source_uuid") or line.get("uuid")


d = sys.argv[1]
threads = collections.defaultdict(list)   # agent id ("" for the main thread) -> items in stream order
clients = []                              # messages a client sent into the main thread
rewind_req, cancel_req, recalled = {}, {}, set()
agent_calls = {}                          # tool_use id of a main-thread Agent call -> its input
started = {}                              # tool_use id -> (task_started payload with a prompt, created_at)
first_payload = {}                        # agent id -> its first user or assistant event's payload
env = {"cwd": None, "version": None}
first_env = None
session_id = None
after_boundary = False                    # a main-thread boundary came after the last assistant line
counts = collections.Counter()


def add(agent, kind, seq, **fields):
    threads[agent].append({"kind": kind, "seq": seq, "env": env, **fields})


def add_line(agent, line, seq, *, tool_uses=(), tool_results=(), boundary=False, replay=False):
    add(agent, "line", seq, line=line, tool_uses=list(tool_uses), tool_results=list(tool_results),
        boundary=boundary, replay=replay, event_uuid=line["uuid"])


for e in stream.read_events(os.path.join(d, "session-events.jsonl")):
    p = e.get("payload") or {}
    t, sub = e.get("event_type"), p.get("subtype")
    seq = int(e["sequence_num"])
    agent = p.get("agent_id") or ""
    if t in ("user", "assistant") or (t == "system" and sub in ("init", "compact_boundary")):
        session_id = session_id or p.get("session_id")
    if t == "control_request":
        req = p.get("request") or {}
        if req.get("subtype") == "rewind_conversation":
            rewind_req[p.get("request_id")] = req
        elif req.get("subtype") == "cancel_async_message":
            cancel_req[p.get("request_id")] = req.get("message_uuid")
        continue
    if t == "control_response":
        r = p.get("response") or {}
        answer = r.get("response") or {}
        if r.get("request_id") in rewind_req and answer.get("rewound"):
            add("", "rewind", seq, target=rewind_req[r["request_id"]].get("target_message_uuid"))
        elif r.get("request_id") in cancel_req and answer.get("cancelled"):
            recalled.add(cancel_req[r["request_id"]])
        continue
    if t == "result" and not agent:
        add("", "result", seq)
        continue
    if t == "system" and sub == "init" and not agent:
        env = {"cwd": p.get("cwd") or env["cwd"], "version": p.get("claude_code_version") or env["version"]}
        first_env = first_env or env
        add("", "init", seq, uuids=p.get("user_message_uuids") or [])
        continue
    if t == "system" and sub == "status" and not agent and p.get("user_message_uuids"):
        add("", "status", seq, uuids=p["user_message_uuids"])
        continue
    if t == "system" and sub == "task_started" and p.get("tool_use_id") and p.get("prompt"):
        started.setdefault(p["tool_use_id"], (p, e["created_at"]))
        continue
    if t == "system" and sub in ("compact_boundary", "informational", "model_refusal_no_fallback"):
        line = {"parentUuid": None, "isSidechain": bool(agent)}
        if agent:
            line["agentId"] = agent
        line.update({"type": "system", "subtype": sub})
        if sub == "compact_boundary":
            line.update({"logicalParentUuid": p.get("logical_parent_uuid"), "content": "Conversation compacted",
                         "level": "info", "compactMetadata": camel(p.get("compact_metadata") or {})})
        elif sub == "informational":
            line.update({"content": p.get("content"), "isMeta": False, "level": p.get("level")})
        else:
            line.update({REFUSAL_FIELDS[k]: p[k] for k in REFUSAL_FIELDS if k in p})
            line.update({"isMeta": False, "level": "warning"})
        line.update({"uuid": stream.event_uuid(e), "timestamp": ms_iso(e["created_at"])})
        counts[f"{sub} lines (timestamp from created_at)"] += 1
        if sub == "compact_boundary" and not agent:
            after_boundary = True
        add_line(agent, line, seq, boundary=sub == "compact_boundary")
        continue
    if t not in ("user", "assistant"):
        continue
    if not agent and e.get("received_at"):
        clients.append({"seq": seq, "payload": p, "event": e})
        continue
    first_payload.setdefault(agent, p)
    msg = p.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    line = {"parentUuid": None, "isSidechain": bool(agent)}
    if agent:
        line["agentId"] = agent
    line.update({"type": t, "message": msg, "uuid": stream.event_uuid(e)})
    line["timestamp"] = p.get("timestamp") or ms_iso(e["created_at"])
    if not p.get("timestamp"):
        counts["user and assistant lines without a payload timestamp (created_at used)"] += 1
    if agent:
        summary = (t == "user" and p.get("isSynthetic") and not p.get("isReplay")
                   and text_of(content).startswith(SUMMARY_PREFIXES))
    else:
        summary = t == "user" and bool(p.get("isSynthetic")) and after_boundary
        after_boundary = after_boundary and not summary and t != "assistant"
    for k, v in p.items():
        if k in RENAME and v is not None:
            line[RENAME[k]] = v
    if summary:
        line.update({"isCompactSummary": True, "isVisibleInTranscriptOnly": True})
        counts["compaction summaries"] += 1
    elif p.get("isSynthetic"):
        line["isMeta"] = True
    if t == "assistant" and not agent:
        for b in blocks:
            if b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task"):
                agent_calls[b.get("id")] = b.get("input") or {}
    if summary and agent:
        boundary = {"parentUuid": None, "isSidechain": True, "agentId": agent, "type": "system",
                    "subtype": "compact_boundary", "logicalParentUuid": None, "content": "Conversation compacted",
                    "level": "info", "uuid": made_uuid("compact_boundary", line["uuid"]),
                    "timestamp": line["timestamp"]}
        add_line(agent, boundary, seq, boundary=True)
        counts["subagent compaction boundaries made before a summary"] += 1
    add_line(agent, line, seq,
             tool_uses=[b.get("id") for b in blocks if t == "assistant" and b.get("type") == "tool_use"],
             tool_results=[b.get("tool_use_id") for b in blocks if t == "user" and b.get("type") == "tool_result"],
             replay=t == "user" and not agent and bool(p.get("isReplay")) and isinstance(p.get("origin"), dict))

if not session_id:
    sys.exit("the events do not hold a session_id, which the transcript file names need")
session_id = layout.checked_id(session_id, "session id")
first_env = first_env or {"cwd": "/", "version": None}


# --- main thread: place each client message where the worker took it -------------------------

def client_line(c, queued, item_env):
    p, e = c["payload"], c["event"]
    synthetic = bool(p.get("isMeta") or p.get("isSynthetic"))
    human = not synthetic        # the user wrote it; its bard_message_id can be empty
    if queued:
        att = {"type": "queued_command", "prompt": (p.get("message") or {}).get("content"),
               "source_uuid": p["uuid"], "commandMode": "prompt"}
        if human:
            att["origin"] = {"kind": "human"}
        att["timestamp"] = ms_iso(e["created_at"])
        if human:
            att["humanTurn"] = True
        if synthetic:
            att["isMeta"] = True
        line = {"parentUuid": None, "isSidechain": False, "attachment": att, "type": "attachment",
                "uuid": made_uuid("queued_command", p["uuid"]), "timestamp": ms_iso(e["created_at"])}
        counts["client messages written as queued_command attachments"] += 1
    else:
        line = {"parentUuid": None, "isSidechain": False, "type": "user", "message": p.get("message"),
                "uuid": p["uuid"], "timestamp": ms_iso(e.get("received_at") or e["created_at"])}
        if synthetic:
            line["isMeta"] = True
        if human:
            line["origin"] = {"kind": "human"}
            line["turnOrigin"] = "human"
            content = (p.get("message") or {}).get("content")
            typed = content if isinstance(content, str) else ([x.get("text") or "" for x in content or []
                                                                if isinstance(x, dict) and x.get("type") == "text"] or [""])[-1]
            if not typed.startswith("/"):
                line["promptSource"] = "sdk"      # the recorded slash command's line lacks it
        if p.get("timestamp"):
            line["sentAtMs"] = epoch_ms(p["timestamp"])
        if p.get("client_platform"):
            line["clientPlatform"] = p["client_platform"]
        counts["client messages written as user lines"] += 1
    return {"kind": "line", "seq": c["seq"], "env": item_env, "line": line, "tool_uses": [],
            "tool_results": [], "boundary": False, "replay": False, "event_uuid": p["uuid"]}


main = threads[""]
listed = collections.defaultdict(list)    # message uuid -> [(index in main, marker kind, seq)]
for i, it in enumerate(main):
    if it["kind"] in ("init", "status"):
        for u in it["uuids"]:
            listed[u].append((i, it["kind"], it["seq"]))
insert = collections.defaultdict(list)    # index in main -> client lines to place before it
for c in clients:
    u = c["payload"].get("uuid")
    if u in recalled:
        counts["recalled messages left out"] += 1
        continue
    later = [(i, kind) for i, kind, s in listed.get(u, []) if s > c["seq"]]
    if later:
        at, queued = later[0][0], not any(kind == "init" for _, kind in later)
    else:
        # The worker took it at received_at: it goes before the first line the worker wrote
        # after that time. Queued task notifications and agent messages hold the time they were
        # queued, not written, and system lines the server's time, so they are passed over.
        received = seconds(c["event"].get("received_at") or c["event"]["created_at"])
        at = next((i for i, it in enumerate(main) if it["seq"] > c["seq"]), len(main))
        while at < len(main) and not (main[at]["kind"] == "line" and not main[at]["replay"]
                                      and main[at]["line"].get("type") in ("user", "assistant")
                                      and seconds(main[at]["line"]["timestamp"]) > received):
            at += 1
        queued = False
        counts["client messages placed by the time the worker received them (not listed by an init or status event)"] += 1
    item_env = main[at]["env"] if at < len(main) else env
    insert[at].append(client_line(c, queued, item_env))
placed = []
for i in range(len(main) + 1):
    placed += insert.get(i, [])
    if i < len(main):
        placed.append(main[i])
main = threads[""] = placed

# A message the worker queued itself opens a turn when it follows an init whose
# user_message_uuids is empty, and that init follows a result. Otherwise the container has it
# as an attachment.
for i, it in enumerate(main):
    if not it.get("replay"):
        continue
    steps = [x for x in reversed(main[:i]) if x["kind"] in ("line", "init", "result", "status")]
    opens = (len(steps) >= 2 and steps[0]["kind"] == "init" and not steps[0]["uuids"]
             and steps[1]["kind"] == "result")
    if opens:
        counts["worker-queued messages written as user lines (they open a turn)"] += 1
        continue
    line = it["line"]
    att = {"type": "queued_command", "prompt": (line.get("message") or {}).get("content"),
           "source_uuid": line["uuid"],
           "commandMode": "task-notification" if line["origin"].get("kind") == "task-notification" else "prompt",
           "origin": line["origin"], "timestamp": line["timestamp"]}
    if line.get("isMeta"):
        att["isMeta"] = True
    it["line"] = {"parentUuid": None, "isSidechain": False, "attachment": att, "type": "attachment",
                  "uuid": made_uuid("queued_command", line["uuid"]), "timestamp": line["timestamp"]}
    counts["worker-queued messages written as queued_command attachments"] += 1


# --- links ------------------------------------------------------------------------------------

def link(items):
    """Give each line its parentUuid, cwd, sessionId and version; return the lines in order."""
    out, tail, tool_line, parent_of, line_of = [], None, {}, {}, {}
    for it in items:
        if it["kind"] == "rewind":
            target = line_of.get(it["target"])
            if target is None:
                counts["rewinds whose message is not a line"] += 1
                continue
            tail = parent_of[target]
            counts["rewinds applied"] += 1
            continue
        if it["kind"] != "line":
            continue
        line = it["line"]
        if it["boundary"]:
            if line.get("logicalParentUuid") is None:
                line["logicalParentUuid"] = tail
        else:
            line["parentUuid"] = tail
            for tr in it["tool_results"]:
                if tr in tool_line:
                    line["parentUuid"] = line["sourceToolAssistantUUID"] = tool_line[tr]
        for tu in it["tool_uses"]:
            tool_line[tu] = line["uuid"]
        line.update({"cwd": it["env"]["cwd"] or first_env["cwd"], "sessionId": session_id,
                     "version": it["env"]["version"] or first_env["version"]})
        parent_of[line["uuid"]] = line["parentUuid"]
        line_of[it["event_uuid"]] = line["uuid"]
        tail = line["uuid"]
        out.append(line)
    return out


files = {}
for agent, items in threads.items():
    if agent:
        p0 = first_payload.get(agent) or {}
        call = p0.get("parent_tool_use_id")
        prompt = (agent_calls.get(call) or {}).get("prompt") or (started.get(call) or ({}, None))[0].get("prompt")
        if p0.get("subagent_type") != "fork" and prompt:
            created = (started.get(call) or (None, None))[1]
            ts = ms_iso(created) if created else items[0]["line"]["timestamp"]
            line = {"parentUuid": None, "isSidechain": True, "agentId": agent, "type": "user",
                    "message": {"role": "user", "content": prompt}, "uuid": made_uuid("prompt", agent),
                    "timestamp": ts}
            items = [{"kind": "line", "seq": -1, "env": items[0]["env"], "line": line, "tool_uses": [],
                      "tool_results": [], "boundary": False, "replay": False, "event_uuid": line["uuid"]}] + items
            counts["subagent prompt lines made from the Agent call"] += 1
    files[agent] = link(items)


# --- recorded lines ---------------------------------------------------------------------------

recorded = collections.defaultdict(list)
tp = layout.recorded_lines(d)
if os.path.exists(tp):
    with open(tp) as f:
        for raw in f:
            r = json.loads(raw) if raw.strip() else {}
            if r.get("payload") is not None:
                recorded[r.get("session_agent_id") or ""].append(r["payload"])
for agent, rows in recorded.items():
    lines = files.setdefault(agent, [])
    rec_ids = {source_of(x) for x in rows} | {x.get("uuid") for x in rows}
    if rows[0].get("parentUuid") is None and rows[0].get("type") != "system":
        pos = 0                    # the recorded lines start where the transcript starts
    else:
        pos = next((i for i, o in enumerate(lines) if source_of(o) in rec_ids), None)
    if pos is None:
        pos = len(lines)
        counts["recorded transcripts that do not share a line with the events, written after them"] += 1
    # Lines made without an event (prompt lines, subagent boundaries) give way to the recorded
    # ones; a line from an event that the recorded lines lack is kept after them.
    kept = [o for o in lines[pos:] if source_of(o) not in rec_ids and source_of(o) not in made]
    files[agent] = lines[:pos] + rows + kept
    counts["recorded lines written as teleport-events returned them"] += len(rows)
    counts["lines made from the events that recorded lines replace"] += len(lines) - pos - len(kept)
    counts["lines from events that the recorded lines lack, written after them"] += len(kept)


# --- write ------------------------------------------------------------------------------------

def write_jsonl(file_path, lines):
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "w") as f:
        for o in lines:
            f.write(json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n")


cwd = first_env["cwd"] or "/"
for agent in files:
    if agent:
        layout.checked_id(agent, "agent id")     # refuse before any file is written
main_lines = files.pop("", [])
write_jsonl(layout.main_transcript(d, cwd, session_id), main_lines)
print("main", layout.main_transcript(d, cwd, session_id), len(main_lines), "lines")
by_uuid = {o["uuid"]: o for o in main_lines if "uuid" in o}
call_line = {}
for o in main_lines:
    c = (o.get("message") or {}).get("content") if o.get("type") == "assistant" else None
    for b in c if isinstance(c, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            call_line.setdefault(b.get("id"), o)
for agent, lines in sorted(files.items()):
    p0 = first_payload.get(agent) or {}
    call = p0.get("parent_tool_use_id")
    head = []
    if p0.get("subagent_type") == "fork":
        ref = {"type": "fork-context-ref", "agentId": agent, "parentSessionId": session_id}
        o = call_line.get(call)
        if o is not None:
            # The fork starts from the context sent with the API message that made the call.
            mid = (o.get("message") or {}).get("id")
            while (by_uuid.get(o.get("parentUuid")) or {}).get("type") == "assistant" and \
                    (by_uuid[o["parentUuid"]].get("message") or {}).get("id") == mid:
                o = by_uuid[o["parentUuid"]]
            ref["parentLastUuid"] = o.get("parentUuid")
        head.append(ref)
    write_jsonl(layout.subagent_transcript(d, cwd, session_id, agent), head + lines)
    meta = {"agentType": p0.get("subagent_type")}
    if p0.get("subagent_type") == "fork":
        meta["isFork"] = True
    meta["description"] = p0.get("task_description")
    if call:
        meta["toolUseId"] = call
    st = (started.get(call) or ({}, None))[0]
    if st.get("spawn_depth") is not None:
        meta["spawnDepth"] = st["spawn_depth"]
    for k in ("model", "name"):
        if (agent_calls.get(call) or {}).get(k):
            meta[k] = agent_calls[call][k]
    with open(layout.subagent_meta(d, cwd, session_id, agent), "w") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    print("agent", agent, len(head + lines), "lines", meta["agentType"], meta["description"])
for k, v in sorted(counts.items()):
    print(f"{v:7d}  {k}")
