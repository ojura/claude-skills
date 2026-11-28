"""Check the transcript files that session_transcripts.py writes against the session's records.

usage: python3 -I verify_transcripts.py <dir> [--json <file>]

<dir> is a dump directory with session-events.jsonl and teleport-events.jsonl
(session_events.py), conversation.json (fetch.py; optional) and the rebuilt files under
<dir>/container/ (layout.py). Each mismatch is printed on a line of its own, "<CHECK>
<file>:<line> <detail>" with lines numbered from 1, and a count per check follows. The exit
status is 1 when any mismatch is found, otherwise 0. --json writes the mismatches to a file as
a list of objects. Every mismatch is printed and counted, whatever its kind.

The checker does not use the splitter's code. Its expectations come from these records:

- Recorded lines. GET /v1/code/sessions/{id}/teleport-events returns transcript lines as
  Claude Code wrote them in the container, and session_events.py keeps them in
  <dir>/teleport-events.jsonl: the main thread's rows, then the subagents' rows (each with
  session_agent_id). For the main thread, and for each subagent that was compacted, the rows
  start with the lines the last compaction kept (the preserved segment listed in its
  compactMetadata) and run to the end. For a subagent that was never compacted they start at
  its first line. Without the file these checks are reported as not run. From the first
  recorded row of a file to its end, the rebuilt file must contain exactly the recorded rows,
  in their order, each equal to its recorded line key by key.
- The event stream: which lines exist (user and assistant events, and the system events
  compact_boundary, informational and model_refusal_no_fallback), their messages, uuids,
  agent ids, timestamps and the fields mapped below.
- cancel_async_message requests answered {"cancelled": true}: the message whose uuid they give
  was recalled and must not be written at all.
- rewind_conversation responses: precedingAssistantUuid is the nearest assistant line above
  the target message that is not virtual (is_virtual), and the first message the client sends
  after the response continues from there.
- user_message_uuids of init and status events: a claude.ai message listed first by an init
  started a turn and is a user line; one that status events list and init events never list
  was queued during a turn and is a queued_command attachment whose source_uuid is the
  event's uuid. In the recorded main thread this holds for 6 of 6 and 4 of 4 messages.
- The claude.ai tree (conversation.json): every message on the active branch is on the chain
  from the main file's last line, every other message is off it, and the nearest claude.ai
  message above each message line is the one the tree puts above it.

Rules that the recorded lines confirm (12,370 rows: 342 of the main thread, 12,028 of 18
subagents):

- A line's parent is the line before it in the file, except that a tool result's parent is the
  line holding its tool call, a compaction boundary's parent is null (its logicalParentUuid
  points to the line before the compaction), the first line of a file has a null parent, and
  the first line written after a rewind continues from the rewound message's parent. The 12,351
  rows after the first row of each of the 19 recorded ranges follow this, the 9 ranges that
  start at a transcript's first line start with a null parent, and 3,788 tool-result rows have
  sourceToolAssistantUUID equal to their parent (the other 4 are the forks' second lines,
  checked as the start of a fork's file).
- Lines that come from worker events are in the file in the order of their sequence numbers
  (7,543 recorded rows that are events, every adjacent pair in order).
- A worker line's timestamp is its event's payload timestamp. A claude.ai message written as a
  user line has a timestamp within 21 ms of the event's received_at (6 recorded); one written
  as a queued attachment has a timestamp from the event's payload timestamp to 50 ms after its
  created_at (4 recorded, 36 to 43 ms after created_at). Recorded timestamps have the form
  2026-11-27T11:17:27.100Z.
- Lines other than attachments appear in the order they were written: across the recorded rows
  no such line is more than 0.183 s earlier than a line before it, and the checker allows 0.5 s
  (TIME_SLACK). A queued item (a queued_command attachment, or a task notification or agent
  message replayed into the thread, marked isReplay) holds the time it was queued, so it must
  only come after every line written before that time.

Fields outside the recorded range. Each line must have parentUuid, isSidechain, type, uuid,
timestamp and sessionId, and a subagent line agentId. cwd and version may be present and then
equal the cwd and claude_code_version of the init event of the process that wrote the line: the
latest init before the event, or for a claude.ai message the latest init up to the first init
or status event that lists it (for a line before the first init, the first init). The recorded
rows do not contain cwd and version. A user or assistant line holds its event's message, the
only record there although it is not always the message Claude Code wrote: of the 7,542
recorded rows that are user or assistant events, 4,642 assistant rows have another stop_reason
and usage (the event's stop_reason is null), and 28 user rows hold as a string what the event
holds as text blocks (27 synthetic messages and one slash command, whose row holds the
command's text). A tool result holds sourceToolAssistantUUID. The event fields in FIELD_NAMES
keep their value under their transcript name. A claude.ai message written as a user line holds
origin {"kind": "human"}, turnOrigin "human" and sentAtMs, the event's timestamp in
milliseconds (6 of 6 recorded rows), and may hold promptSource "sdk" (5 of 6). A compaction
summary (an isSynthetic user event whose text says the session is being continued from a
previous conversation) holds isCompactSummary and isVisibleInTranscriptOnly, both true, and not
isMeta. Whether a line must have one of these fields depends on the Claude Code version that
wrote it (requestId, for example, is on 658 of the 4,647 recorded assistant rows that are
events): the checker requires such a field only for the versions where every recorded row whose
event gives the field contains it. Local transcripts decide the system lines: every one of
1,736 compaction boundaries has content "Conversation compacted" and level "info" (1,177 also
isMeta false); every one of 4,335 informational lines has content, level and isMeta false;
every one of 590 refusal lines has level "warning", isMeta false, originalModel, requestId,
apiRefusalCategory, apiRefusalExplanation and refusedUserMessageUuid (null in 61). A compaction
boundary also holds logicalParentUuid and the event's compact_metadata as compactMetadata with
camelCase keys (extra keys allowed). Any other key is reported, because the records do not give
its value.

Subagent files. The stream has no compaction boundary of a subagent, but it has the summary
that follows each one, and in the recorded rows each of the 10 compaction summaries follows its
boundary, with only a session_context and a date attachment line between them, which the stream
lacks. So a subagent file outside the recorded range must hold a boundary line before each
summary line, with only attachment lines between them, with a null parent, logicalParentUuid
equal to the line before it and the boundary fields above; its compactMetadata and timestamp
are not checked. A file exists for each agent with events or recorded rows, next to a meta file
with agentType, description and toolUseId from the events, spawnDepth from task_started, isFork
only for a fork (as true), and name and model when the Agent call's input has them. A fork's
file starts with a fork-context- ref line (agentId, parentSessionId, parentLastUuid), then an
assistant line holding the Agent call and a user line with its tool result and the fork
instructions. Any other subagent's file starts with a user line holding the prompt given in
task_started. parentLastUuid must be the parent of the first assistant line of the API response
that made the Agent call, as in 622 of the 685 local forks measured in ~/.claude/projects (main
files up to 400 MB); in 15 others it is the line before a run of attachment lines, and in the
remaining 48 another attachment or system line.

Not checked, because the records do not give the value: a fork's contextLength, the fork
instructions text outside the recorded range, the other keys of a queued_command attachment
(delivery_id, commandMode, origin), the timestamps of compaction boundaries and of the
informational and refusal lines (only that they are not later than the event's created_at),
the prompt line's timestamp, whether a worker task notification outside the recorded range
was queued or started a turn (no init or status lists them), and the parent of the first
recorded line of a compacted subagent, which is a line the stream does not contain. These are
counted at the end.
"""
import sys, os, re, json, bisect, argparse, collections, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout, stream

TIME_SLACK = 0.5          # seconds; see the docstring
CLIENT_LINE_SLACK = 0.05  # seconds a claude.ai line's timestamp may differ from received_at, or follow a queued attachment's created_at
TS_FORM = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
LINE_SUBTYPES = ("compact_boundary", "informational", "model_refusal_no_fallback")
# Event payload field -> the transcript field that holds the same value. The recorded rows hold
# these names; isSynthetic is recorded as isMeta.
FIELD_NAMES = {"request_id": "requestId", "tool_use_result": "toolUseResult",
               "thinking_display": "thinkingDisplay", "thinking_duration_ms": "thinkingDurationMs",
               "wire_tool_inputs": "wireToolInputs", "wire_ingest_context": "wireIngestContext",
               "is_api_error_message": "isApiErrorMessage", "error": "error",
               "api_error": "apiError", "api_error_params": "apiErrorParams",
               "api_error_status": "apiErrorStatus", "api_error_type": "apiErrorType",
               "origin": "origin", "refused_message_id": "refusedMessageId",
               "refusal_retry": "refusalRetry", "client_platform": "clientPlatform",
               "is_virtual": "isVirtual", "original_model": "originalModel",
               "api_refusal_category": "apiRefusalCategory",
               "api_refusal_explanation": "apiRefusalExplanation",
               "refused_user_message_uuid": "refusedUserMessageUuid",
               "isMeta": "isMeta", "isSynthetic": "isMeta"}
SUMMARY_TEXT = "This session is being continued from a previous conversation"

def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def camel(o):
    if isinstance(o, dict):
        return {re.sub(r"_([a-z0-9])", lambda m: m.group(1).upper(), k): camel(v) for k, v in o.items()}
    if isinstance(o, list):
        return [camel(v) for v in o]
    return o


def blocks(line):
    m = line.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


class Report:
    def __init__(self):
        self.bad, self.unchecked = [], collections.Counter()

    def __call__(self, check, where, n, key, detail=""):
        self.bad.append({"check": check, "file": where, "line": n, "key": key, "detail": detail})


# ---- the records ----

class Records:
    """Everything the checker reads from session-events.jsonl, conversation.json and the cache."""

    def __init__(self, d):
        self.ev = {}                                  # uuid -> transcript event
        self.order = collections.defaultdict(list)    # agent ("" = main) -> uuids in sequence order
        self.recalled, self.rewinds = set(), []
        self.first_listed, self.init_first, self.init_any = {}, set(), set()
        self.inits = []                               # (seq, cwd, version) of main-thread inits
        self.started, self.calls, self.agent_info = {}, {}, {}
        sessions = collections.Counter()
        requests, cancels = {}, {}
        for e in stream.read_events(os.path.join(d, "session-events.jsonl")):
            p = e.get("payload") or {}
            t, sub, seq = e["event_type"], p.get("subtype"), int(e["sequence_num"])
            agent = p.get("agent_id") or ""
            if p.get("session_id"):
                sessions[p["session_id"]] += 1
            if t == "control_request":
                r = p.get("request") or {}
                if r.get("subtype") == "rewind_conversation":
                    requests[p.get("request_id")] = (seq, r)
                elif r.get("subtype") == "cancel_async_message":
                    cancels[p.get("request_id")] = r.get("message_uuid")
                continue
            if t == "control_response":
                r = p.get("response") or {}
                rid, body = r.get("request_id"), r.get("response") or {}
                if rid in cancels and body.get("cancelled") is True:
                    self.recalled.add(cancels[rid])
                if rid in requests:
                    self.rewinds.append({"seq": requests[rid][0], "response_seq": seq,
                                         "target": requests[rid][1].get("target_message_uuid"),
                                         "preceding": body.get("precedingAssistantUuid"),
                                         "rewound": body.get("rewound")})
                continue
            if t == "system" and sub in ("init", "status") and not agent:
                listed = p.get("user_message_uuids") or []
                for i, u in enumerate(listed):
                    self.first_listed.setdefault(u, seq)
                    if sub == "init":
                        self.init_any.add(u)
                        if i == 0:
                            self.init_first.add(u)
                if sub == "init":
                    self.inits.append((seq, p.get("cwd"), p.get("claude_code_version")))
                continue
            if t == "system" and sub == "task_started" and p.get("tool_use_id"):
                self.started[p["tool_use_id"]] = p
                continue
            if not (t in ("user", "assistant") or (t == "system" and sub in LINE_SUBTYPES)):
                continue
            u = stream.event_uuid(e)
            self.ev[u] = {"uuid": u, "seq": seq, "type": t, "sub": sub, "agent": agent, "p": p,
                          "source": e.get("source"), "created": e.get("created_at"),
                          "received": e.get("received_at")}
            self.order[agent].append(u)
            if agent and agent not in self.agent_info:
                self.agent_info[agent] = {"type": p.get("subagent_type"), "description": p.get("task_description"),
                                          "call": p.get("parent_tool_use_id")}
            if t == "assistant":
                for b in blocks(p):
                    if b.get("type") == "tool_use" and b.get("name") in ("Agent", "Task"):
                        self.calls[b.get("id")] = {"agent": agent, "block": b, "input": b.get("input") or {}}
        self.session_id = sessions.most_common(1)[0][0] if sessions else None
        self.first_cwd = self.inits[0][1] if self.inits else None
        self.init_seqs = [s for s, _, _ in self.inits]
        self.cm, self.leaf = {}, None
        conv = os.path.join(d, "conversation.json")
        if os.path.exists(conv):
            c = json.load(open(conv))
            self.cm = {m["uuid"]: m for m in c["chat_messages"]}
            self.leaf = c.get("current_leaf_message_uuid")
        self.recorded = None
        rp = layout.recorded_lines(d)
        if os.path.exists(rp):
            self.recorded = collections.defaultdict(list)
            for row in stream.read_events(rp):
                self.recorded[row.get("session_agent_id") or ""].append(row["payload"])

    def init_at(self, seq):
        """The latest main-thread init before seq; for an event before the first init, the first."""
        if not self.inits:
            return None, None, None
        return self.inits[max(bisect.bisect_right(self.init_seqs, seq) - 1, 0)]

    def writer_init(self, u):
        """The init event of the process that wrote the line: for a claude.ai message the latest
        init up to the first init or status that lists it, otherwise the latest before the event."""
        e = self.ev[u]
        return self.init_at(self.first_listed.get(u, e["seq"]) if self.client(u) else e["seq"])

    def summary(self, u):
        """True for the user event that holds a compaction's summary."""
        e = self.ev.get(u)
        if not e or e["type"] != "user" or not e["p"].get("isSynthetic"):
            return False
        c = (e["p"].get("message") or {}).get("content")
        text = c if isinstance(c, str) else " ".join(b.get("text", "") for b in c if isinstance(b, dict)) if isinstance(c, list) else ""
        return SUMMARY_TEXT in text

    def client(self, u):
        e = self.ev.get(u)
        return bool(e and e["type"] == "user" and e["received"])

    def queued_item(self, u):
        """True for an event whose timestamp is the time it was queued, not written."""
        e = self.ev[u]
        if e["p"].get("isReplay"):
            return True
        return self.client(u) and u in self.first_listed and u not in self.init_any

    def write_time(self, u):
        """(seconds, kind): kind "exact" for the time the line was written, "queued" for the time
        it was queued, None when the records do not give it."""
        e = self.ev[u]
        if self.client(u):
            if u in self.first_listed and u not in self.init_any:
                return when(e["created"]), "queued"
            return when(e["received"]), "exact"
        if e["p"].get("timestamp"):
            return when(e["p"]["timestamp"]), ("queued" if e["p"].get("isReplay") else "exact")
        return None, None


# ---- fields the recorded rows show are always written ----

def expected_fields(R, u):
    """The fields an event's line holds besides the structural ones: (name, value, rule). rule is
    "required" when every line of local transcripts of that kind has the field, "learned" when
    the recorded rows decide it (learn_required), "optional" when a line may leave it out."""
    e = R.ev[u]
    p = e["p"]
    out = []
    refusal = e["sub"] == "model_refusal_no_fallback"
    for key, name in FIELD_NAMES.items():
        # A refusal line keeps a null field: 61 of the 590 local refusal lines hold
        # refusedUserMessageUuid null.
        if (p.get(key) is None and not (refusal and key in p)) or (key == "isSynthetic" and R.summary(u)):
            continue
        out.append((name, True if key == "isSynthetic" else p[key], "required" if refusal else "learned"))
    if e["sub"] in ("informational", "model_refusal_no_fallback"):
        # Local transcripts: every one of 4,335 informational and 590 refusal lines has isMeta
        # false and a level, and every refusal line has level "warning".
        out += [("isMeta", False, "required"),
                ("level", p.get("level") if e["sub"] == "informational" else "warning", "required")]
    if R.client(u) and e["type"] == "user":
        ts = when(p.get("timestamp"))
        out += [("origin", {"kind": "human"}, "learned"), ("turnOrigin", "human", "learned"),
                ("promptSource", "sdk", "optional")]
        if ts is not None:
            out.append(("sentAtMs", int(round(ts * 1000)), "learned"))
    if R.summary(u):
        out += [("isCompactSummary", True, "learned"), ("isVisibleInTranscriptOnly", True, "learned")]
    if e["sub"] == "compact_boundary":
        out += BOUNDARY_FIELDS
    return out


# Local transcripts: all 1,736 compaction boundaries have this content and level; 1,177 have
# isMeta false and the others leave it out.
BOUNDARY_FIELDS = [("content", "Conversation compacted", "required"), ("level", "info", "required"),
                   ("isMeta", False, "optional")]


def base_keys(agent):
    return {"parentUuid", "isSidechain", "type", "uuid", "timestamp", "sessionId", "cwd", "version"} | (
        {"agentId"} if agent else set())


def learn_required(R):
    """(field, Claude Code version, main or subagent) -> True when every recorded row whose event
    gives the field contains it."""
    seen = collections.defaultdict(lambda: [0, 0])
    for agent, rows in (R.recorded or {}).items():
        for row in rows:
            u = row.get("uuid")
            if u not in R.ev:
                continue
            version = R.writer_init(u)[2]
            for name, _, rule in expected_fields(R, u):
                if rule == "learned":
                    s = seen[(name, version, bool(agent))]
                    s[0] += name in row
                    s[1] += 1
    return {key: present == total for key, (present, total) in seen.items()}


# ---- one file ----

def check_file(R, rep, required, agent, path, label):
    raw_lines = open(path).read().split("\n")
    lines = []
    for n, raw in enumerate(raw_lines, 1):
        if not raw.strip():
            continue
        try:
            lines.append((n, json.loads(raw)))
        except ValueError:
            rep("UNREADABLE LINE", label, n, f"line {n}", raw[:80])
    is_fork = bool(agent) and (R.agent_info.get(agent) or {}).get("type") == "fork"
    refs = [(n, o) for n, o in lines if "uuid" not in o]
    body = [(n, o) for n, o in lines if "uuid" in o]
    for n, o in refs:
        if not (is_fork and n == lines[0][0] and o.get("type") == "fork-context-ref"):
            rep("UNEXPECTED REFERENCE LINE", label, n, f"ref {n}", json.dumps(o)[:120])
    pos, dup = {}, set()
    for i, (n, o) in enumerate(body):
        if o["uuid"] in pos:
            dup.add(o["uuid"])
            rep("UUID WRITTEN TWICE IN THE FILE", label, n, o["uuid"])
        pos.setdefault(o["uuid"], i)
    line_of = lambda u: body[pos[u]][0] if u in pos else None

    # what each line is
    kind = []
    rec_rows = (R.recorded or {}).get(agent) or []
    rec = {r["uuid"]: r for r in rec_rows if r.get("uuid")}
    for i, (n, o) in enumerate(body):
        u = o["uuid"]
        e = R.ev.get(u)
        att = o.get("attachment") if o.get("type") == "attachment" else None
        src = att.get("source_uuid") if isinstance(att, dict) and att.get("type") == "queued_command" else None
        if e:
            kind.append(("event", u))
            if e["agent"] != agent:
                rep("LINE IN THE WRONG FILE", label, n, u, f"its event belongs to {e['agent'] or 'the main thread'}")
        elif src in R.ev:
            kind.append(("queued", src))
            if R.ev[src]["agent"] != agent:
                rep("LINE IN THE WRONG FILE", label, n, u, f"its source event belongs to {R.ev[src]['agent'] or 'the main thread'}")
        elif u in rec:
            kind.append(("recorded", u))
        elif agent and o.get("subtype") == "compact_boundary" and i + 1 < len(body) and R.summary(body[i + 1][1]["uuid"]):
            kind.append(("boundary", u))      # the stream has no subagent boundaries; see the docstring
        else:
            kind.append(("other", u))
    source = lambda i: kind[i][1] if kind[i][0] in ("event", "queued") else None

    # the recorded range
    matched = set()
    if rec_rows:
        present = [r["uuid"] for r in rec_rows if r["uuid"] in pos]
        for r in rec_rows:
            if r["uuid"] not in pos:
                rep("RECORDED LINE MISSING", label, None, r["uuid"],
                    f"{r.get('type')} {r.get('subtype') or (r.get('attachment') or {}).get('type') or ''} at {r.get('timestamp')}")
        if present:
            start = pos[present[0]]
            for a, b in zip(present, present[1:]):
                if pos[b] < pos[a]:
                    rep("RECORDED LINES OUT OF ORDER", label, line_of(b), b, f"recorded after line {line_of(a)}")
            for i in range(start, len(body)):
                if body[i][1]["uuid"] not in rec:
                    rep("LINE INSIDE THE RECORDED RANGE THAT THE RECORDED TRANSCRIPT LACKS", label, body[i][0], body[i][1]["uuid"], describe(body[i][1]))
            for u in present:
                o, r = body[pos[u]][1], rec[u]
                matched.add(u)
                diffs = [k for k in sorted(set(o) | set(r)) if o.get(k, MISSING) != r.get(k, MISSING)]
                if diffs:
                    rep("DIFFERS FROM THE RECORDED LINE", label, line_of(u), u,
                        "; ".join(f"{k}: {diff_detail(o.get(k, MISSING), r.get(k, MISSING))}" for k in diffs))

    # the start of a subagent file
    if agent:
        check_start(R, rep, agent, is_fork, lines, body, label)

    # lines outside the recorded range: event, form, content, fields, timestamps
    for i, (n, o) in enumerate(body):
        u = o["uuid"]
        if u in matched:
            continue
        k, s = kind[i]
        if k == "other":
            if not (agent and i < (2 if is_fork else 1)):
                rep("LINE WITHOUT A RECORD", label, n, u, describe(o))
            continue
        if k == "boundary":
            check_made_boundary(R, rep, agent, o, body[i - 1][1]["uuid"] if i else None, label, n)
            continue
        check_line(R, rep, required, agent, o, s, k, label, n)
        if R.summary(s):
            j = i - 1
            while j >= 0 and body[j][1].get("type") == "attachment":
                j -= 1
            if j < 0 or body[j][1].get("subtype") != "compact_boundary":
                rep("COMPACTION SUMMARY WITHOUT A BOUNDARY BEFORE IT", label, n, u)

    # parents
    tool_line, prev = {}, None
    cut = rewind_cuts(R, agent, body, pos, kind) if not agent else {}
    for i, (n, o) in enumerate(body):
        u, par = o["uuid"], o.get("parentUuid", MISSING)
        if par is MISSING:
            pass   # reported by check_line or the recorded comparison
        elif par is not None:
            if par == u:
                rep("PARENT IS THE LINE ITSELF", label, n, u)
            elif par not in pos:
                if u in matched and par == rec[u].get("parentUuid"):
                    rep.unchecked["recorded lines whose recorded parent is a line the records do not contain"] += 1
                else:
                    rep("PARENT NOT IN THE FILE", label, n, u, par)
            elif pos[par] > i:
                rep("PARENT COMES LATER IN THE FILE", label, n, u, f"parent at line {line_of(par)}")
        calls = [b.get("tool_use_id") for b in blocks(o) if b.get("type") == "tool_result"] if o.get("type") == "user" else []
        if u not in matched and not (agent and i < (2 if is_fork else 1) and kind[i][0] == "other"):
            if i == 0:
                want, why = None, "the first line"
            elif o.get("subtype") == "compact_boundary":
                want, why = None, "a compaction boundary"
            elif calls:
                want, why = tool_line.get(calls[0], "(no line holds the tool call)"), "the line holding its tool call"
            elif u in cut:
                want, why = cut[u], "the rewound message's parent"
            else:
                want, why = prev, "the line before it"
            if par is not MISSING and par != want:
                rep("WRONG PARENT", label, n, u, f"parent {where_is(par, pos, body)}, expected {why}: {where_is(want, pos, body)}")
            if calls and o.get("sourceToolAssistantUUID") != tool_line.get(calls[0]):
                rep("WRONG sourceToolAssistantUUID", label, n, u, f"{o.get('sourceToolAssistantUUID')} != {tool_line.get(calls[0])}")
        if o.get("type") == "assistant":
            for b in blocks(o):
                if b.get("type") == "tool_use":
                    tool_line[b.get("id")] = u
        prev = u

    # order
    top_seq, top_time = -1, None
    for i, (n, o) in enumerate(body):
        s = source(i)
        if s and R.ev[s]["source"] == "worker":
            if R.ev[s]["seq"] < top_seq:
                rep("OUT OF SEQUENCE ORDER", label, n, o["uuid"], f"event {R.ev[s]['seq']} after event {top_seq}")
            top_seq = max(top_seq, R.ev[s]["seq"])
        if s and R.client(s) and s in R.first_listed and top_seq > R.first_listed[s]:
            rep("AFTER THE REQUEST THAT INCLUDED IT", label, n, o["uuid"],
                f"listed by event {R.first_listed[s]}, placed after event {top_seq}")
    times = [line_time(R, rec, matched, body[i][1], source(i)) for i in range(len(body))]
    for i, (t, k) in enumerate(times):
        if k == "exact" and top_time is not None and t < top_time - TIME_SLACK:
            rep("WRITTEN BEFORE A LINE ABOVE IT", label, body[i][0], body[i][1]["uuid"], f"{top_time - t:.3f} s earlier")
        if k == "exact":
            top_time = t if top_time is None else max(top_time, t)
    low = None
    for i in range(len(body) - 1, -1, -1):
        t, k = times[i]
        if k == "queued" and low is not None and low < t - TIME_SLACK:
            rep("QUEUED ITEM BELOW A LINE WRITTEN BEFORE IT WAS QUEUED", label, body[i][0], body[i][1]["uuid"], f"{t - low:.3f} s")
        if k == "exact":
            low = t if low is None else min(low, t)
    return {"body": body, "pos": pos, "kind": kind}


MISSING = object()


def describe(o):
    att = o.get("attachment") if isinstance(o.get("attachment"), dict) else {}
    return f"{o.get('type')} {o.get('subtype') or att.get('type') or ''} {' '.join(b.get('type', '') for b in blocks(o))} {o.get('timestamp')}"


def diff_detail(a, b):
    if a is MISSING:
        return "missing in the rebuilt line"
    if b is MISSING:
        return "not in the recorded line"
    if isinstance(a, dict) and isinstance(b, dict):
        ks = sorted(k for k in set(a) | set(b) if a.get(k, MISSING) != b.get(k, MISSING))
        return "differs at " + ", ".join(ks[:8])
    return f"{json.dumps(a)[:60]} != {json.dumps(b)[:60]}"


def where_is(u, pos, body):
    if u is None:
        return "null"
    return f"line {body[pos[u]][0]}" if u in pos else str(u)


def line_time(R, rec, matched, o, s):
    if o["uuid"] in matched:
        r = rec[o["uuid"]]
        if r.get("type") == "attachment":
            att = r.get("attachment") or {}
            return (when(r.get("timestamp")), "queued") if att.get("type") == "queued_command" else (None, None)
        if r.get("subtype") == "compact_boundary":
            return None, None
        if s and R.ev[s]["p"].get("isReplay"):
            return when(r.get("timestamp")), "queued"
        return when(r.get("timestamp")), "exact"
    if s:
        if R.ev[s]["sub"] in LINE_SUBTYPES:
            return None, None
        return R.write_time(s)
    return None, None


def check_line(R, rep, required, agent, o, u, k, label, n):
    e = R.ev[u]
    p = e["p"]
    if k == "queued":
        att = o["attachment"]
        if att.get("prompt") != (p.get("message") or {}).get("content"):
            rep("QUEUED PROMPT DIFFERS FROM ITS EVENT", label, n, o["uuid"])
        rep.unchecked["queued_command keys other than type, prompt and source_uuid"] += 1
    elif o.get("type") != e["type"]:
        rep("WRONG LINE TYPE", label, n, u, f"{o.get('type')}, the event is {e['type']}")
    if R.client(u):
        want = "line" if u in R.init_first else "queued" if (u in R.first_listed and u not in R.init_any) else None
        if want and want != ("queued" if k == "queued" else "line"):
            rep("WRONG FORM", label, n, o["uuid"], "a user line: init lists it first" if want == "line"
                else "a queued_command attachment: a status lists it and no init does")
        if want is None:
            rep.unchecked["claude.ai messages whose form the records do not give"] += 1
    elif p.get("isReplay"):
        rep.unchecked["replayed task notifications and agent messages outside the recorded range (form)"] += 1
    # fields
    for key in ("parentUuid", "isSidechain", "type", "uuid", "timestamp", "sessionId"):
        if key not in o:
            rep("FIELD MISSING", label, n, f"{o['uuid']} {key}")
    if o.get("isSidechain", MISSING) not in (MISSING, bool(agent)):
        rep("WRONG FIELD VALUE", label, n, f"{o['uuid']} isSidechain", str(o.get("isSidechain")))
    if o.get("sessionId", MISSING) not in (MISSING, R.session_id):
        rep("WRONG FIELD VALUE", label, n, f"{o['uuid']} sessionId", str(o.get("sessionId")))
    if agent and o.get("agentId") != agent:
        rep("WRONG FIELD VALUE" if "agentId" in o else "FIELD MISSING", label, n, f"{o['uuid']} agentId", str(o.get("agentId")))
    if not agent and "agentId" in o:
        rep("WRONG FIELD VALUE", label, n, f"{o['uuid']} agentId", "a main-thread line")
    _, cwd, version = R.writer_init(u)
    for key, want in (("cwd", cwd), ("version", version)):
        if key in o and (o[key] is None or o[key] != want):
            rep("WRONG FIELD VALUE", label, n, f"{o['uuid']} {key}", f"{o[key]!r}, the writer's init has {want!r}")
    allowed = base_keys(agent)
    if k == "queued":
        allowed.add("attachment")
    else:
        if e["type"] in ("user", "assistant"):
            allowed.add("message")
            if o.get("message") != p.get("message"):
                rep("MESSAGE DIFFERS FROM ITS EVENT", label, n, u)
            if any(b.get("type") == "tool_result" for b in blocks(p)):
                allowed.add("sourceToolAssistantUUID")
        else:
            allowed |= {"subtype", "content"}
            if o.get("subtype") != e["sub"]:
                rep("WRONG FIELD VALUE", label, n, f"{u} subtype", str(o.get("subtype")))
            if e["sub"] == "compact_boundary":
                allowed |= {"logicalParentUuid", "compactMetadata"}
                if o.get("logicalParentUuid") != p.get("logical_parent_uuid"):
                    rep("WRONG FIELD VALUE", label, n, f"{u} logicalParentUuid", str(o.get("logicalParentUuid")))
                cm, want = o.get("compactMetadata"), camel(p.get("compact_metadata") or {})
                if not isinstance(cm, dict) or any(cm.get(x, MISSING) != v for x, v in want.items()):
                    rep("WRONG FIELD VALUE" if "compactMetadata" in o else "FIELD MISSING", label, n, f"{u} compactMetadata")
            elif o.get("content") != p.get("content"):
                rep("WRONG FIELD VALUE" if "content" in o else "FIELD MISSING", label, n, f"{u} content")
        for name, want, rule in expected_fields(R, u):
            allowed.add(name)
            if name in o:
                if o[name] != want:
                    rep("WRONG FIELD VALUE", label, n, f"{u} {name}", f"{json.dumps(o[name])[:60]} != {json.dumps(want)[:60]}")
            elif rule == "required" or (rule == "learned" and required.get((name, version, bool(agent)))):
                rep("FIELD MISSING", label, n, f"{u} {name}", f"expected {json.dumps(want)[:60]}")
            elif rule == "learned" and (name, version, bool(agent)) not in required:
                rep.unchecked[f"fields without recorded rows of their Claude Code version: {name}"] += 1
    for key in o:
        if key not in allowed:
            rep("FIELD WITHOUT A RECORD", label, n, f"{o['uuid']} {key}", json.dumps(o[key])[:60])
    # timestamp
    ts = o.get("timestamp")
    if ts is not None and (not isinstance(ts, str) or not TS_FORM.fullmatch(ts)):
        rep("TIMESTAMP FORM", label, n, o["uuid"], str(ts))
    t = when(ts) if isinstance(ts, str) and TS_FORM.fullmatch(ts) else None
    if t is None:
        return
    if R.client(u):
        if k == "queued":
            lo, hi = when(p.get("timestamp")) or when(e["created"]), when(e["created"]) + CLIENT_LINE_SLACK
            if not (lo - 0.001 <= t <= hi):
                rep("WRONG TIMESTAMP", label, n, o["uuid"], f"{ts}, expected from the payload timestamp to 50 ms after created_at {e['created']}")
        elif abs(t - when(e["received"])) > CLIENT_LINE_SLACK:
            rep("WRONG TIMESTAMP", label, n, o["uuid"], f"{ts}, received_at {e['received']}")
    elif p.get("timestamp"):
        if ts != p["timestamp"]:
            rep("WRONG TIMESTAMP", label, n, o["uuid"], f"{ts}, the event has {p['timestamp']}")
    else:
        if t > when(e["created"]) + CLIENT_LINE_SLACK:
            rep("WRONG TIMESTAMP", label, n, o["uuid"], f"{ts}, after the event's created_at {e['created']}")
        rep.unchecked["timestamps the records bound only from above (boundaries, informational and refusal lines)"] += 1


def check_made_boundary(R, rep, agent, o, before, label, n):
    """A subagent compaction boundary, which the splitter has to make: its summary is in the
    stream, the boundary is not."""
    u = o["uuid"]
    allowed = base_keys(agent) | {"subtype", "logicalParentUuid", "compactMetadata", "content", "level", "isMeta"}
    for key in ("isSidechain", "sessionId", "agentId", "timestamp"):
        if key not in o:
            rep("FIELD MISSING", label, n, f"{u} {key}")
    if o.get("isSidechain") is not True or o.get("sessionId") != R.session_id or o.get("agentId") != agent:
        rep("WRONG FIELD VALUE", label, n, f"{u} isSidechain, sessionId or agentId")
    if o.get("logicalParentUuid") != before:
        rep("WRONG FIELD VALUE", label, n, f"{u} logicalParentUuid", f"{o.get('logicalParentUuid')}, the line before it is {before}")
    for name, want, rule in BOUNDARY_FIELDS:
        if name in o and o[name] != want:
            rep("WRONG FIELD VALUE", label, n, f"{u} {name}", json.dumps(o[name])[:60])
        elif name not in o and rule == "required":
            rep("FIELD MISSING", label, n, f"{u} {name}")
    for key in o:
        if key not in allowed:
            rep("FIELD WITHOUT A RECORD", label, n, f"{u} {key}", json.dumps(o[key])[:60])
    ts = o.get("timestamp")
    if ts is not None and (not isinstance(ts, str) or not TS_FORM.fullmatch(ts)):
        rep("TIMESTAMP FORM", label, n, u, str(ts))
    rep.unchecked["compactMetadata and timestamp of subagent compaction boundaries"] += 1


def nearest(u, par, pos, body, test, limit):
    """Walk up from u's parent; at a compaction boundary continue at its logicalParentUuid, or at
    the line before the boundary when that line is not in the file. Returns the first line that
    passes test, or None."""
    seen, x, steps = set(), par.get(u), 0
    while x is not None and x in pos and x not in seen and steps < limit:
        seen.add(x)
        steps += 1
        if test(x):
            return x
        o = body[pos[x]][1]
        nx = par.get(x)
        if nx is None and o.get("subtype") == "compact_boundary":
            lp = o.get("logicalParentUuid")
            nx = lp if lp in pos else (body[pos[x] - 1][1]["uuid"] if pos[x] > 0 else None)
        x = nx
    return None


def rewind_cuts(R, agent, body, pos, kind):
    """First line after each rewind response -> the rewound message's parent."""
    cut = {}
    line_of_event = {}
    for i, (k, s) in enumerate(kind):
        if k in ("event", "queued"):
            line_of_event[s] = i
    for rw in R.rewinds:
        t = line_of_event.get(rw["target"])
        if t is None:
            continue
        for i in range(t + 1, len(body)):
            k, s = kind[i]
            if k in ("event", "queued") and R.ev[s]["seq"] > rw["response_seq"]:
                cut[body[i][1]["uuid"]] = body[t][1].get("parentUuid")
                break
    return cut


def check_start(R, rep, agent, is_fork, lines, body, label):
    info = R.agent_info.get(agent) or {}
    call = R.calls.get(info.get("call")) or {}
    prompt = (R.started.get(info.get("call")) or {}).get("prompt") or call.get("input", {}).get("prompt")
    if is_fork:
        if not lines or lines[0][1].get("type") != "fork-context-ref":
            rep("FORK REFERENCE LINE MISSING", label, 1, agent)
        if len(body) < 2:
            rep("FORK START MISSING", label, None, agent)
            return
        (n1, a), (n2, b) = body[0], body[1]
        if a.get("type") != "assistant" or a.get("parentUuid") is not None or [x.get("id") for x in blocks(a) if x.get("type") == "tool_use"] != [info.get("call")]:
            rep("FORK START MISSING", label, n1, a["uuid"], "the first line must be an assistant line holding the Agent call, with a null parent")
        rb = blocks(b)
        if b.get("type") != "user" or b.get("parentUuid") != a["uuid"] or not rb or rb[0].get("type") != "tool_result" \
                or rb[0].get("tool_use_id") != info.get("call") or not any(x.get("type") == "text" for x in rb[1:]):
            rep("FORK START MISSING", label, n2, b["uuid"], "the second line must be a user line with the Agent call's result and the fork instructions")
        rep.unchecked["fork instructions text outside the recorded range"] += 1
        return
    if not body:
        rep("PROMPT LINE MISSING", label, None, agent)
        return
    n, o = body[0]
    c = (o.get("message") or {}).get("content")
    text = c if isinstance(c, str) else "".join(x.get("text", "") for x in blocks(o) if x.get("type") == "text") if isinstance(c, list) else None
    if o.get("type") != "user" or o.get("parentUuid") is not None or text != prompt:
        rep("PROMPT LINE MISSING", label, n, o["uuid"], "the first line must be a user line holding the task_started prompt, with a null parent")


def check_meta(R, rep, agent, path, label):
    info = R.agent_info.get(agent) or {}
    want = {"agentType": info.get("type"), "description": info.get("description"), "toolUseId": info.get("call")}
    if info.get("type") == "fork":
        want["isFork"] = True
    st = R.started.get(info.get("call")) or {}
    if st.get("spawn_depth") is not None:
        want["spawnDepth"] = st["spawn_depth"]
    inp = (R.calls.get(info.get("call")) or {}).get("input") or {}
    for k in ("name", "model"):
        if inp.get(k):
            want[k] = inp[k]
    if not os.path.exists(path):
        rep("META FILE MISSING", label, None, agent)
        return
    try:
        meta = json.load(open(path))
    except ValueError:
        rep("UNREADABLE META FILE", label, None, agent)
        return
    for k in sorted(set(want) | set(meta)):
        if k not in want:
            rep("META KEY WITHOUT A RECORD", label, None, f"{agent} {k}", json.dumps(meta[k])[:60])
        elif meta.get(k, MISSING) != want[k]:
            rep("WRONG META VALUE" if k in meta else "META KEY MISSING", label, None, f"{agent} {k}",
                f"{json.dumps(meta.get(k))[:60]}, expected {json.dumps(want[k])[:60]}")


def check_fork_ref(R, rep, agent, sub_lines, main, label):
    info = R.agent_info.get(agent) or {}
    if not sub_lines or sub_lines[0].get("type") != "fork-context-ref":
        return
    ref = sub_lines[0]
    want = {"type": "fork-context-ref", "agentId": agent, "parentSessionId": R.session_id}
    body, pos = main["body"], main["pos"]
    call_line = next((o for _, o in body if o.get("type") == "assistant" and any(
        b.get("type") == "tool_use" and b.get("id") == info.get("call") for b in blocks(o))), None)
    if call_line is None:
        rep("FORK CALL NOT IN THE MAIN FILE", label, 1, agent, str(info.get("call")))
    else:
        # The parent of the first assistant line of the API response that made the call. Tool
        # results of the same response can sit between its assistant lines.
        x, first, mid = call_line, call_line, (call_line.get("message") or {}).get("id")
        while x is not None:
            if x.get("type") == "assistant":
                if (x.get("message") or {}).get("id") != mid:
                    break
                first = x
            par = x.get("parentUuid")
            x = body[pos[par]][1] if par in pos else None
        want["parentLastUuid"] = first.get("parentUuid")
    for k in sorted(set(want) | set(ref)):
        if k == "contextLength":
            rep.unchecked["fork contextLength"] += 1
        elif k not in want:
            rep("FORK REFERENCE KEY WITHOUT A RECORD", label, 1, f"{agent} {k}")
        elif ref.get(k, MISSING) != want[k]:
            rep("WRONG FORK REFERENCE", label, 1, f"{agent} {k}", f"{ref.get(k)}, expected {want[k]}")


# ---- the whole dump ----

def check(d, rep):
    R = Records(d)
    if R.recorded is None:
        rep.unchecked[f"recorded-line checks: {os.path.basename(layout.recorded_lines(d))} is missing (session_events.py writes it)"] += 1
    required = learn_required(R)
    if R.session_id is None or R.first_cwd is None:
        rep("STREAM WITHOUT A SESSION ID OR INIT", d, None, "session")
        return R
    try:
        main_path = layout.main_transcript(d, R.first_cwd, R.session_id)
    except ValueError as ex:
        rep("SESSION ID UNUSABLE IN A PATH", d, None, "session", str(ex))
        return R
    rel = lambda x: os.path.relpath(x, d)
    for f in layout.find_main_transcripts(d):
        if f != main_path:
            rep("UNEXPECTED FILE", rel(f), None, rel(f))
    agents = sorted(set(R.agent_info) | {a for a in (R.recorded or {}) if a})
    expected_subs = {}
    for a in agents:
        try:
            expected_subs[layout.subagent_transcript(d, R.first_cwd, R.session_id, a)] = a
        except ValueError as ex:
            rep("AGENT ID UNUSABLE IN A PATH", d, None, a, str(ex))
    for f in layout.find_subagent_transcripts(d):
        if f not in expected_subs:
            rep("UNEXPECTED FILE", rel(f), None, rel(f))
    files = {"": main_path, **{a: f for f, a in expected_subs.items()}}
    results = {}
    for a, f in files.items():
        if not os.path.exists(f):
            rep("FILE MISSING", rel(f), None, a or "main")
            continue
        results[a] = check_file(R, rep, required, a, f, rel(f))
        if a:
            check_meta(R, rep, a, layout.subagent_meta(d, R.first_cwd, R.session_id, a), rel(f))
    for a, f in files.items():
        if a and (R.agent_info.get(a) or {}).get("type") == "fork" and "" in results and os.path.exists(f):
            first = [json.loads(x) for x in open(f).read().split("\n")[:1] if x.strip()]
            check_fork_ref(R, rep, a, first, results[""], rel(f))
    # every event written once, in its file; recalled messages not at all
    written = collections.Counter()
    for a, res in results.items():
        for k, s in res["kind"]:
            if k in ("event", "queued"):
                written[s] += 1
    for u, e in R.ev.items():
        label = rel(files.get(e["agent"], "")) if e["agent"] in files else e["agent"]
        if u in R.recalled:
            if written[u]:
                rep("RECALLED MESSAGE WRITTEN", label, None, u, "cancel_async_message answered cancelled: true")
        elif written[u] == 0:
            rep("EVENT NOT WRITTEN", label, None, u, f"event {e['seq']} {e['type']} {e['sub'] or ''}")
        elif written[u] > 1:
            rep("EVENT WRITTEN MORE THAN ONCE", label, None, u, f"{written[u]} times")
    if "" in results:
        check_main_chain(R, rep, results[""], rel(main_path))
    return R


def check_main_chain(R, rep, res, label):
    body, pos, kind = res["body"], res["pos"], res["kind"]
    par = {o["uuid"]: o.get("parentUuid") for _, o in body}
    lineno = lambda u: body[pos[u]][0] if u in pos else None
    real_assistant = lambda u: body[pos[u]][1].get("type") == "assistant" and not (
        kind[pos[u]][0] == "event" and R.ev[u]["p"].get("is_virtual"))
    line_of_event = {s: body[i][1]["uuid"] for i, (k, s) in enumerate(kind) if k in ("event", "queued")}
    limit = len(body) + 1
    for rw in R.rewinds:
        if rw["rewound"] is not True:
            rep.unchecked["rewind responses without rewound: true"] += 1
            continue
        t = line_of_event.get(rw["target"])
        if t is None:
            rep("REWOUND MESSAGE NOT IN THE FILE", label, None, rw["target"], f"rewind at event {rw['seq']}")
            continue
        got = nearest(t, par, pos, body, real_assistant, limit)
        if got != rw["preceding"]:
            rep("REWOUND MESSAGE ON THE WRONG CHAIN", label, lineno(t), t,
                f"nearest assistant line above it is {where_is(got, pos, body)}, the rewind response gives {where_is(rw['preceding'], pos, body)}")
        nxt = next((u for u in R.order[""] if R.ev[u]["seq"] > rw["response_seq"] and R.client(u)
                    and u not in R.recalled and u in line_of_event), None)
        if nxt is not None:
            got = nearest(line_of_event[nxt], par, pos, body, real_assistant, limit)
            if got != rw["preceding"]:
                rep("RE-SENT MESSAGE ON THE WRONG CHAIN", label, lineno(line_of_event[nxt]), line_of_event[nxt],
                    f"nearest assistant line above it is {where_is(got, pos, body)}, the rewind at event {rw['seq']} gives {where_is(rw['preceding'], pos, body)}")
    if not R.cm:
        rep.unchecked["claude.ai tree checks: conversation.json is missing"] += 1
        return
    msg_line = {}
    for i, (k, s) in enumerate(kind):
        if k in ("event", "queued"):
            b = R.ev[s]["p"].get("bard_message_id")
            if b in R.cm:
                msg_line[b] = body[i][1]["uuid"]
    human_of = {v: k for k, v in msg_line.items()}
    on = set()
    x = body[-1][1]["uuid"] if body else None
    while x is not None and x in pos and x not in on:
        on.add(x)
        nx = par.get(x)
        o = body[pos[x]][1]
        if nx is None and o.get("subtype") == "compact_boundary":
            lp = o.get("logicalParentUuid")
            nx = lp if lp in pos else (body[pos[x] - 1][1]["uuid"] if pos[x] > 0 else None)
        x = nx
    active, a = set(), R.leaf
    while a in R.cm and a not in active:
        active.add(a)
        a = R.cm[a].get("parent_message_uuid")
    for h, u in msg_line.items():
        if h in active and u not in on:
            rep("ACTIVE MESSAGE OFF THE MAIN CHAIN", label, lineno(u), u, f"claude.ai #{R.cm[h]['index']}")
        if h not in active and u in on:
            rep("REPLACED MESSAGE ON THE MAIN CHAIN", label, lineno(u), u, f"claude.ai #{R.cm[h]['index']}")
        want = R.cm[h].get("parent_message_uuid")
        while want in R.cm and not (R.cm[want]["sender"] == "human" and want in msg_line):
            want = R.cm[want].get("parent_message_uuid")
        got = nearest(u, par, pos, body, lambda z: z in human_of, limit)
        got = human_of.get(got)
        if (got if got in R.cm else None) != (want if want in R.cm else None):
            idx = lambda m: f"#{R.cm[m]['index']}" if m in R.cm else "none"
            rep("CHAIN REACHES ANOTHER MESSAGE", label, lineno(u), u,
                f"claude.ai #{R.cm[h]['index']}: nearest message above it on its chain is {idx(got)}, claude.ai puts {idx(want)} above it")


def main():
    ap = argparse.ArgumentParser(description="Check the rebuilt Claude Code transcripts against the session's records.")
    ap.add_argument("dir")
    ap.add_argument("--json", help="also write the mismatches to this file")
    a = ap.parse_args()
    rep = Report()
    check(a.dir, rep)
    order = sorted(rep.bad, key=lambda b: (b["check"], b["file"], b["line"] or 0, b["key"]))
    for b in order:
        print(f"{b['check']} {b['file']}:{b['line'] or '-'} {b['key']} {b['detail']}".rstrip())
    print()
    counts = collections.Counter(b["check"] for b in rep.bad)
    for k, v in sorted(counts.items()):
        print(f"{v:7d}  {k}")
    print(f"{len(rep.bad):7d}  mismatches in total")
    if rep.unchecked:
        print("\nNot checked, because the records do not give the value:")
        for k, v in sorted(rep.unchecked.items()):
            print(f"{v:7d}  {k}")
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep.bad, f, ensure_ascii=False)
    sys.exit(1 if rep.bad else 0)


if __name__ == "__main__":
    main()
