#!/usr/bin/env python3
"""Render the conversation in a Claude Code transcript, for reading it back.

The script follows each message's parent link from the newest message back to the first, so it
renders the conversation as it went on, without abandoned retries. `--scope main` renders the
main session without its workers' records. `--scope sidechain` renders one worker's own records;
for a fork, it leaves out the conversation the fork inherited from its parent and reports where
that inherited part ends (the fork's `fork-context-ref` record).

The conversation is cut into intervals at its compactions. Interval 1 runs from the first message
to the first compaction; the live interval runs from the last compaction to the newest message.
`--intervals` picks which intervals to render, and `--topics` what to render of them.

A summary that /pseudocompact wrote contains the intervals it rendered, and its head record lists
them. A rendering that includes such a summary copies the summary's records, with their interval
markers, and does not render those intervals again. The default, `missing`, renders the intervals
that are neither the live interval nor contained in such a summary; the live interval is already
in the reader's context.

When a message names a parent that was never written, as after a process was killed, the script
goes on from the newest message written before it, and the report and the rendering both say so.
Messages that Claude Code delivers while a turn is running are `attachment` records of type
`queued_command`, not user messages, and render as turns. `<system-reminder>` blocks are removed.

Output is JSONL by default, one record per line:
    {"r": "head", "scope": "main", "topics": [...], "intervals": [3, 4], ...}
    {"r": "interval", "k": 3, "start": "<uuid>", "opened": "compaction (auto)", ...}
    {"i": 12, "r": "user", "t": "..."}
    {"i": 13, "r": "team", "msgs": [{"from": "cli-ux", "idle": "available"}]}
    {"i": 14, "r": "asst", "t": "..."}
    {"i": 15, "r": "calls", "x": [{"n": "Bash", "d": "List the skills repo"}]}
`r` says what a record is: user (typed by the user), team (a message from another agent: a
teammate, a peer session or subagent, or a fork's coordinator), task (a task notification), meta
(text the harness adds, by default shortened to its first line), sys (interrupt markers and other
text the harness adds), asst (the model's text), think (its thinking), calls (a run of tool calls,
with their results when asked for), summary (a compaction's summary), interval (where an interval
starts), copied (where the records copied from a /pseudocompact summary start), break (where a
message's recorded parent link could not be followed, and what the rendering did instead).
`queued: true` marks a message that arrived while a turn was running. `--format md` writes the
same records as prose under banners.

Topics, `--topics` (comma-separated, or `all`; default user,assistant,tool-call-descr):
    user             the user role's text: typed prompts, other agents' messages, task
                     notifications, text the harness adds (shortened, see --meta), interrupt
                     markers
    assistant        the model's text
    thinking         the model's thinking, where the transcript kept its text
    tool-calls       each call's name, id and input, string values cut to --cap characters
    tool-call-descr  each call's name and its `description` input; for a tool without one, its
                     arguments on one line, cut to 80 characters
    tool-results     each call's result, cut to --cap characters
When both tool-calls and tool-call-descr are given, tool-calls applies: the full input includes
the description.

Text the harness adds as a user message, an `isMeta: true` user record without a sender (a
skill's contents, a local-command caveat, a session-name reminder), is shortened to its first
line by default (`--meta stub`); a single skill load can be thousands of lines. A peer's message
is `isMeta: true` too, but it has a sender and renders in full as a team record. `--meta drop`
leaves such text out, and `--meta keep` keeps it whole.

Usage:
    python3 extract.py <SESSION.jsonl | session id> <OUT> [--scope main|sidechain]
        [--agent-id ID] [--topics LIST] [--intervals LIST] [--last N] [--budget TOKENS]
        [--format jsonl|md] [--cap 300] [--meta stub|drop|keep]

`--intervals` takes a comma-separated list of `missing`, `live`, `all`, and interval numbers or
ranges (`3`, `2-4`; 1 is the oldest). The default is `missing` for --scope main, and
`missing,live` for --scope sidechain, whose reader is a successor that has none of the worker's
intervals in its context. `--last N` and `--budget TOKENS` keep only the newest of the selected
intervals.

The report on stdout lists the gaps in the rendering first, if there are any: a message whose
parent was never written, a parent link that leads to a later message, a compaction that the
parent links do not reach. Then it lists the compactions whose parent links loop back to them,
with where the rendering placed their kept messages. The INTERVALS table at the end says what each
interval is, how large its rendering is, and which lines of the output it takes. The Read tool
reads at most about 25k tokens per call, so read a large interval in pages with offset and limit.
"""
import argparse
import collections
import datetime
import glob
import json
import os
import re

SR = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
PROJECTS_DIR = os.path.expanduser("~/.claude/projects")

TOPICS = ("user", "assistant", "thinking", "tool-calls", "tool-call-descr", "tool-results")
DEFAULT_TOPICS = ("user", "assistant", "tool-call-descr")
TOOL_TOPICS = ("tool-calls", "tool-call-descr", "tool-results")
# The topic that selects each kind of turn record. Any of the tool topics selects a calls record,
# and the records that structure the rendering (head, interval, copied, summary, break) always stay.
KIND_TOPIC = {"user": "user", "team": "user", "task": "user", "meta": "user", "sys": "user",
              "asst": "assistant", "think": "thinking"}
NUMBERED = set(KIND_TOPIC) | {"calls", "summary"}
DESCR_WIDTH = 80
# The first characters of a summary /pseudocompact wrote. Its second line is its head record.
MARKER = "[pseudocompact] "


def parse_topics(text):
    names = [t.strip() for t in text.split(",") if t.strip()]
    if not names:
        raise ValueError("--topics is empty")
    if "all" in names:
        if len(names) > 1:
            raise ValueError("--topics all cannot be combined with other topics")
        return TOPICS
    unknown = [t for t in names if t not in TOPICS]
    if unknown:
        raise ValueError("unknown topic %s; the topics are %s, or all"
                         % (", ".join(unknown), ", ".join(TOPICS)))
    return tuple(t for t in TOPICS if t in names)


def parse_intervals(text):
    """The --intervals list as (words, ranges): the words missing, live and all, and numbered
    intervals as (first, last) pairs, 1 being the oldest."""
    words, ranges = set(), []
    for item in (t.strip() for t in text.split(",")):
        if not item:
            continue
        if item in ("missing", "live", "all"):
            words.add(item)
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", item)
        if not m:
            raise ValueError("--intervals takes missing, live, all, a number or a range such as "
                             "2-4, not %r" % item)
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        if first < 1 or last < first:
            raise ValueError("--intervals range %r is empty; intervals count from 1" % item)
        ranges.append((first, last))
    if not words and not ranges:
        raise ValueError("--intervals is empty")
    return words, ranges


def resolve_transcript(arg):
    """A transcript path, or the one file under ~/.claude/projects named by a session id."""
    if os.path.isfile(arg):
        return arg
    hits = sorted(glob.glob(os.path.join(PROJECTS_DIR, "*", glob.escape(arg) + ".jsonl")))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError("%s is not a file, and the folders under %s do not contain %s.jsonl"
                         % (arg, PROJECTS_DIR, arg))
    raise ValueError("session id %s matches several transcripts: %s" % (arg, ", ".join(hits)))


DECODER = json.JSONDecoder()


def records(line):
    """The JSON records on one line, in order; normally there is one. When the harness starts a
    teammate, it writes the teammate's first user record (the brief) and a metadata record
    (agent-name, cost-state) without a newline between them, so json.loads refuses the line, and
    the rendering would lose the worker's first message. Raises ValueError when the rest of the
    line is not a record."""
    out, pos = [], 0
    while pos < len(line):
        obj, end = DECODER.raw_decode(line, pos)
        out.append(obj)
        pos = end
        while pos < len(line) and line[pos].isspace():
            pos += 1
    return out


def load(path):
    """The transcript's records, and the numbers of the lines that are not JSON, which are
    skipped: a line cut off when the process writing it was killed."""
    objs, skipped = [], []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                objs.extend(records(line))
            except Exception:
                skipped.append(n)
    return objs, skipped


GHOST_PREFIX = "pfgk-"
CONTINUATION_PREAMBLE = "This session is being continued from a previous conversation"


def edge(rec):
    """The parent link to follow: logicalParentUuid when the record has one, else parentUuid.
    A compaction boundary has a logicalParentUuid and a null parentUuid, and so does a summary
    written without a boundary before it, such as a fork's pseudocompaction."""
    return rec.get("logicalParentUuid") or rec.get("parentUuid")


def is_boundary(rec):
    return rec.get("type") == "system" and rec.get("subtype") == "compact_boundary"


def is_queued(rec):
    """A message delivered while a turn was running: the user's, a peer's, the
    coordinator's, or a task notification. The harness writes it as an attachment, not a
    user message, and shows it to the model inside a system-reminder."""
    att = rec.get("attachment")
    return (rec.get("type") == "attachment" and isinstance(att, dict)
            and att.get("type") == "queued_command")


def turn_of(rec):
    """The turn in a record, as (role, content, origin, isMeta, commandMode), or None.
    commandMode is None for a message record and the queued command's mode otherwise."""
    msg = rec.get("message")
    if isinstance(msg, dict):
        if msg.get("role") not in ("user", "assistant"):
            return None
        return msg["role"], msg.get("content"), rec.get("origin"), bool(rec.get("isMeta")), None
    if is_queued(rec):
        att = rec["attachment"]
        return ("user", att.get("prompt"), att.get("origin"), bool(att.get("isMeta")),
                att.get("commandMode") or "prompt")
    return None


def content_text(rec):
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                return b["text"]
    return ""


def starts_conversation(rec, belongs):
    """Whether `rec` starts a conversation: a user or assistant record among the selected ones,
    not text the harness added, without a parent link, and neither a compaction summary nor a
    repair marker."""
    return (belongs(rec) and rec.get("type") in ("user", "assistant") and not rec.get("isMeta")
            and not edge(rec) and not rec.get("isCompactSummary")
            and not str(rec.get("uuid", "")).startswith(GHOST_PREFIX))


def walk_to_root(start, index, belongs):
    """Follows the parent links from `start`, and returns the records it passed and why it
    stopped: "origin" at a record that starts a conversation, "preamble" when that record is a
    continuation summary, "fork" when it is a forkedFrom copy, "none" at another record without a
    parent link, "cycle" at a record it passed already, and "dangling" at a parent that is not in
    `index`. A port of walkToRoot in ~/claude-patches/src/pfg-core.js, with the same reasons."""
    cur, seen, path = index.get(start), set(), []
    while cur is not None:
        if cur.get("uuid") in seen:
            return path, "cycle"
        seen.add(cur.get("uuid"))
        path.append(cur)
        if starts_conversation(cur, belongs):
            if content_text(cur).startswith(CONTINUATION_PREAMBLE):
                return path, "preamble"
            if (cur.get("forkedFrom") or {}).get("sessionId"):
                return path, "fork"
            return path, "origin"
        ref = edge(cur)
        if not ref:
            return path, "none"
        nxt = index.get(ref)
        if nxt is None:
            return path, "dangling"
        cur = nxt
    return path, "none"


def repair_preserved_tail_cycles(objs, belongs):
    """Repairs the compactions whose parent links loop back to them, as step P of Patch K does
    (~/claude-patches/src/d1e.js; the rule is the paragraph "An in-file LPU target is not
    automatically a valid ancestor" in docs/invariant.md there).

    A compaction keeps the last few messages before it verbatim
    (compactMetadata.preservedMessages). It can write them under its new summary while its
    boundary's logicalParentUuid names the last of them:

        boundary --lpu--> last kept -> ... -> first kept -> summary -> boundary

    Following the links from the boundary then goes round this loop and does not reach the
    conversation before the compaction. preservedMessages lists the kept messages in order, so
    this function links them in that order, and links the first of them, through a marker record,
    to the nearest record written before the boundary that is neither a kept message nor a marker.
    It repairs this layout only; walk_path reports any other loop.

    Each repair records whether the first kept message's own record already names that record as
    its parent (`recorded`: the compaction relinked only the last kept message); otherwise the
    record was chosen by its position in the file. It also records whether the links from that
    record lead back to the file's only first message that is not a fork copy (`proven`). The
    report and the rendering do not show `proven`, but the marker's uuid depends on it, as in
    Patch K: pfgk-seamClean-<boundary> when the repair is recorded or proven, pfgk-seam-<boundary>
    otherwise, <boundary> being the boundary uuid's first 8 characters. The marker starts the
    interval that the compaction opens, and a pseudocompaction summary lists the uuid of each
    interval's start in its `holds`, so a marker with a different uuid would not match the
    summaries already written.

    Changes `objs`: inserts each marker before its boundary and rewrites the kept messages'
    parent links on every copy of each record. The search for the record before the boundary and
    the following of links see only `index`, the records `belongs` selects, so a record of another
    conversation written just before the boundary (a worker's record in an older main file) is
    never chosen."""
    repairs = []
    index = {o["uuid"]: o for o in objs if "uuid" in o and belongs(o)}
    i = 0
    while i < len(objs):
        b = objs[i]
        if not (is_boundary(b) and belongs(b) and b.get("parentUuid") is None
                and b.get("logicalParentUuid")):
            i += 1
            continue
        meta = b.get("compactMetadata") or {}
        preserved = meta.get("preservedMessages") or {}
        segment = meta.get("preservedSegment") or {}
        uuids = preserved.get("uuids")
        if not isinstance(uuids, list) or not uuids or any(u not in index for u in uuids):
            i += 1
            continue
        head, tail = uuids[0], uuids[-1]
        if b["logicalParentUuid"] != tail or segment.get("tailUuid") not in (None, tail):
            i += 1
            continue
        lpath, reason = walk_to_root(tail, index, belongs)
        if reason != "cycle" or not any(r.get("uuid") == b.get("uuid") for r in lpath):
            i += 1
            continue
        window = set(uuids)
        pred = next((objs[j]["uuid"] for j in range(i - 1, -1, -1)
                     if objs[j].get("uuid") in index and objs[j]["uuid"] not in window
                     and not objs[j]["uuid"].startswith(GHOST_PREFIX)), None)
        if pred is None:
            i += 1
            continue
        recorded = index[head].get("parentUuid") == pred
        firsts = [o for o in objs if starts_conversation(o, belongs)
                  and not (o.get("forkedFrom") or {}).get("sessionId")]
        ppath, preason = walk_to_root(pred, index, belongs)
        proven = (len(firsts) == 1 and preason == "origin"
                  and ppath[-1].get("uuid") == firsts[0].get("uuid")
                  and not any((r.get("forkedFrom") or {}).get("sessionId") for r in ppath)
                  and not any(str(r.get("uuid", "")).startswith(GHOST_PREFIX + "seam-")
                              for r in ppath))
        marker_uuid = "%s%s-%s" % (GHOST_PREFIX, "seamClean" if proven or recorded else "seam",
                                   str(b.get("uuid"))[:8])
        rep = {"boundary": b.get("uuid"), "ts": b.get("timestamp") or "", "tail": tail,
               "count": len(uuids), "predecessor": pred, "recorded": recorded,
               "proven": proven, "summary": preserved.get("anchorUuid"), "marker": marker_uuid}
        marker = {"type": "system", "subtype": "preserved-tail-repair", "uuid": marker_uuid,
                  "parentUuid": pred, "timestamp": b.get("timestamp"),
                  "isSidechain": b.get("isSidechain"), "repair": rep}
        if "agentId" in b:
            marker["agentId"] = b["agentId"]
        cursor = marker_uuid
        for u in uuids:
            for o in objs:
                if o.get("uuid") == u:
                    o["parentUuid"] = cursor
            cursor = u
        objs.insert(i, marker)
        repairs.append(rep)
        index = {o["uuid"]: o for o in objs if "uuid" in o and belongs(o)}
        i += 2
    return repairs


def walk_path(objs, belongs):
    """Follows one conversation from its newest message back to its first. Returns (path,
    breaks): the records, first message first, and the places where a recorded parent link could
    not be followed.

    `belongs` selects every record that can be part of the conversation, tool results and
    attachments included. The newest message, and the message that stands in for a missing
    parent, are chosen among the records of turns: user and assistant records and queued
    messages, so a message that arrived after the last answer (the user's last word to a worker
    that then died) is still the newest. edge() follows logicalParentUuid where a record has one,
    so the links lead on past each compaction.

    First, repair_preserved_tail_cycles repairs the compactions whose parent links loop back to
    them; each repair on the path is returned among the breaks, as kind "preserved-tail", at its
    marker. A parent that was never written is replaced by the newest message written before, a
    link the function infers. Any other link back to a record already on the path is a loop: the
    function reports it and stops there, since placing the rest by the order the file was written
    in would be a guess.
    """
    repairs = repair_preserved_tail_cycles(objs, belongs)
    by = {o["uuid"]: o for o in objs if "uuid" in o and belongs(o)}
    pos, convo = {}, []
    for i, o in enumerate(objs):
        if "uuid" in o and belongs(o):
            pos.setdefault(o["uuid"], i)
            if o.get("type") in ("user", "assistant") or is_queued(o):
                convo.append((i, o))
    leaf = convo[-1][1] if convo else None

    path, breaks, seen = [], [], set()
    cur = leaf
    while cur is not None:
        seen.add(cur.get("uuid"))
        path.append(cur)
        nxt = edge(cur)
        if not nxt:
            break
        if nxt in by and nxt not in seen:
            cur = by[nxt]
            continue
        # The recorded links end here. Only now is the list of earlier messages needed, so
        # following a conversation without a break takes time linear in the file's length.
        here = pos.get(cur.get("uuid"), len(objs))
        earlier = [o for i, o in convo if i < here and o.get("uuid") not in seen]
        brk = {"at": cur.get("uuid"), "ts": cur.get("timestamp") or "", "missing": nxt,
               "orphaned": len(earlier), "bridged": False, "to": None, "to_ts": ""}
        if nxt in seen:
            brk["why"] = "cycle"
            breaks.append(brk)
            break
        # A killed process can leave a parent UUID that was never written. Go on from the
        # newest earlier message among the selected records, and say so in the rendering and
        # in the report.
        brk["why"] = "missing"
        breaks.append(brk)
        if not earlier:
            break
        brk.update(bridged=True, to=earlier[-1].get("uuid"),
                   to_ts=earlier[-1].get("timestamp") or "")
        cur = earlier[-1]
    on_path = {o.get("uuid") for o in path}
    for rep in repairs:
        if rep["marker"] in on_path:
            breaks.append({"at": rep["marker"], "ts": rep["ts"], "why": "preserved-tail",
                           "missing": rep["tail"], "orphaned": 0, "bridged": True,
                           "to": rep["predecessor"], "to_ts": "", "repair": rep})
    path.reverse()
    breaks.reverse()
    return path, breaks


def break_note(brk):
    """The note the rendering puts where a message's recorded parent link could not be
    followed."""
    if brk["why"] == "preserved-tail":
        rep = brk["repair"]
        where = ("which the first of them names as its parent" if rep["recorded"] else
                 "the last record written before the compaction apart from the kept messages")
        return ("The compaction at boundary %s kept the last %d messages before it, but its parent "
                "links loop back to it. Its summary follows, then those messages in the order the "
                "compaction recorded, placed after %s, %s."
                % (rep["boundary"], rep["count"], rep["predecessor"], where))
    if brk["why"] == "cycle":
        return ("The message below names as its parent %s, a message that comes after it, so the "
                "rendering starts here." % brk["missing"])
    if brk["bridged"]:
        return ("The message below names a parent, %s, that was never written, as happens when a "
                "process is killed. The messages above are the newest ones written before it, not "
                "its recorded parent, so the two parts may not have followed each other."
                % brk["missing"])
    return ("The message below names a parent, %s, that was never written, and the file does not "
            "have an earlier message to go on from, so the rendering starts here." % brk["missing"])


def active_path(objs):
    """The main conversation, first message first, and the places where its recorded links
    could not be followed."""
    return walk_path(objs, lambda o: not o.get("isSidechain"))


def sidechain_path(objs, requested_agent_id=None):
    """One worker's own records, without the conversation it inherited, as (path, breaks, agent
    id, its last fork-context-ref or None, the number of its fork-context-refs).

    A fork's transcript starts with a `fork-context-ref` record, followed by the fork's own
    records, whose `isSidechain` field is true. The reference has no UUID and no parent link, so
    it is returned separately. A general-purpose worker may not have a reference; its first
    message is then its first record without a parent.
    """
    ids = []
    for o in objs:
        if (o.get("isSidechain") and o.get("type") in ("user", "assistant")
                and isinstance(o.get("agentId"), str) and o["agentId"] not in ids):
            ids.append(o["agentId"])
    if requested_agent_id is not None:
        if requested_agent_id not in ids:
            raise ValueError("the transcript does not contain user or assistant records of agent %s"
                             % requested_agent_id)
        agent_id = requested_agent_id
    elif len(ids) == 1:
        agent_id = ids[0]
    elif not ids:
        raise ValueError("the transcript does not contain a worker's user or assistant records")
    else:
        raise ValueError("the transcript contains the records of several workers (%s); pick one "
                         "with --agent-id" % ", ".join(ids))

    belongs = lambda o: o.get("isSidechain") and o.get("agentId") == agent_id
    path, breaks = walk_path(objs, belongs)
    references = [o for o in objs
                  if o.get("type") == "fork-context-ref" and o.get("agentId") == agent_id]
    reference = references[-1] if references else None
    return path, breaks, agent_id, reference, len(references)


def meta_stub(txt, node):
    first = txt.lstrip().splitlines()[0].strip()
    if len(first) > 100:
        first = first[:100] + "…"
    src = node.get("sourceToolUseID")
    via = " | from tool call %s" % src if src else ""
    count = txt.count("\n") + 1
    return ("[[harness text, shortened to its first line: %s (%d line%s%s)]]"
            % (first, count, "" if count == 1 else "s", via))


MSG_RE = re.compile(
    r"<(teammate-message|agent-message|cross-session-message)\b([^>]*)>(.*?)</\1>", re.S)
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
WRAPPER_RE = re.compile(r"Another Claude session sent a message(?: while you were working)?:")
CAUTION_RE = re.compile(
    r"(?:This came from another Claude session|That \"other Claude session\" is an agent)"
    r".*?permission laundering\.", re.S)
TASK_RE = re.compile(r"<(task-id|status|summary|result|output-file|tool-use-id)>(.*?)</\1>", re.S)
USAGE_RE = re.compile(r"<(subagent_tokens|tool_uses|duration_ms)>(.*?)</\1>", re.S)


def parse_messages(text):
    """The agent message blocks in `text` as records, and the text around them, as (msgs,
    residue); (None, None) when `text` does not contain a block.

    Three wrappers hold another agent's words: `<teammate-message teammate_id=... color=...
    summary=...>` from a team member, `<agent-message from=...>` from a subagent or teammate
    of this session, and `<cross-session-message from=... from-name=... from-mode=...>` from
    another session, whose `from` is its address and `from-name` its name. A teammate block's
    body is either an agent's report or a JSON idle notification; both are parsed into fields.
    The harness's text around the blocks ("Another Claude session sent a message:" and a
    paragraph about permission laundering, in one of two wordings) is dropped; any other text
    around the blocks is kept as the residue.
    """
    blocks = MSG_RE.findall(text)
    if not blocks:
        return None, None
    msgs = []
    for tag, attrs, body in blocks:
        at = dict(ATTR_RE.findall(attrs))
        body = body.strip()
        if tag == "teammate-message":
            m = {"from": at.get("teammate_id", "?")}
            if at.get("summary"):
                m["summary"] = at["summary"]
        elif at.get("from-name"):
            m = {"from": at["from-name"]}
            if at.get("from"):
                m["addr"] = at["from"]
        else:
            m = {"from": at.get("from", "?")}
        if at.get("from-mode"):
            m["mode"] = at["from-mode"]
        try:
            payload = json.loads(body)
        except Exception:
            payload = None
        if isinstance(payload, dict) and payload.get("type") == "idle_notification":
            m["idle"] = payload.get("idleReason") or "?"
            if payload.get("failureReason"):
                m["why"] = payload["failureReason"]
            if payload.get("timestamp"):
                m["at"] = payload["timestamp"]
        elif body:
            m["t"] = body
        msgs.append(m)
    residue = MSG_RE.sub("", text)
    residue = WRAPPER_RE.sub("", residue)
    residue = CAUTION_RE.sub("", residue)
    residue = residue.strip()
    return msgs, (residue or None)


def parse_task(text):
    """A <task-notification>'s fields as a record, or None when `text` does not contain any of
    them. The <note> element is left out: it is the same sentence in every notification, and a
    notification comes each time the agent stops."""
    d = {k: v.strip() for k, v in TASK_RE.findall(text)}
    if not d:
        return None
    rec = {k.replace("task-id", "task").replace("output-file", "out").replace("tool-use-id", "call"): v
           for k, v in d.items() if v}
    usage = {k: v.strip() for k, v in USAGE_RE.findall(text)}
    if usage:
        rec["usage"] = usage
    return rec


# Framing that the harness or super-subagent puts around a message's own words in a worker's
# transcript. The words are rendered, the framing is not.
USER_MID_TURN = "The user sent a new message while you were working:\n"
COORDINATOR_MID_TURN = "The coordinator sent a message while you were working:\n"
MID_TURN_TAILS = ("\n\nThis is how Claude Code surfaces messages the user sends mid-turn",
                  "\n\nAddress this before completing your current task.")
FORK_BOILERPLATE_RE = re.compile(r"\A<fork-boilerplate>.*?</fork-boilerplate>\s*", re.S)
DIRECTIVE_FOLLOWS = "Your directive is the following user message."
DIRECTIVE_PREFIX = "Your directive:"
# super-subagent's WORKER_CHILD_BOOTSTRAP (super_subagent.py), which it writes with line
# breaks; matched with any whitespace between its words.
CHILD_BOOTSTRAP = ("You are the child created by the parent's completed execution of the "
                   "super-subagent workflow.\n\nEverything before this message is inherited "
                   "reference.\nExecute the following directive from the parent yourself.")
CHILD_BOOTSTRAP_RE = re.compile(r"\A" + r"\s+".join(map(re.escape, CHILD_BOOTSTRAP.split())) + r"\s*")
LOCAL_COMMAND_RE = re.compile(
    r"\A\s*<command-name>(.*?)</command-name>\s*(?:<command-message>.*?</command-message>\s*)?"
    r"(?:<command-args>(.*?)</command-args>\s*)?\Z", re.S)
LOCAL_OUTPUT_RE = re.compile(r"\A\s*<local-command-(stdout|stderr)>(.*?)</local-command-\1>\s*\Z", re.S)
LOCAL_CAVEAT_RE = re.compile(r"\A\s*<local-command-caveat>.*?</local-command-caveat>\s*\Z", re.S)
FRAMING_STUBS = {
    "fork": "[[fork boilerplate left out]]",
    "bootstrap": ("[[super-subagent's bootstrap left out: the records above are the history "
                  "this child was copied from]]"),
}


def unwrap(text):
    """A message's own words and the framing around them, as (words, framing). framing is
    "mid-turn" (the user's or the coordinator's message delivered while the worker ran), "fork"
    (a fork's boilerplate, with the parent's directive after it when the directive came in the
    same message), "bootstrap" (super-subagent's bootstrap of a child copied from a worker; the
    whole text is framing), "command" (a slash command the user ran, as `/name args`, or its
    output), "caveat" (the harness's note before a command's records; the whole text is framing)
    or None."""
    for prefix in (USER_MID_TURN, COORDINATOR_MID_TURN):
        if text.startswith(prefix):
            words = text[len(prefix):]
            for tail in MID_TURN_TAILS:
                cut = words.rfind(tail)
                if cut >= 0:
                    words = words[:cut]
                    break
            return words.strip(), "mid-turn"
    m = FORK_BOILERPLATE_RE.match(text)
    if m:
        rest = text[m.end():].strip()
        # super-subagent's seed for a child of a worker without a fork-context-ref puts its
        # bootstrap after the boilerplate, where a directive would otherwise be.
        boot = CHILD_BOOTSTRAP_RE.match(rest)
        if boot:
            return rest[boot.end():].strip(), "bootstrap"
        if rest == DIRECTIVE_FOLLOWS:
            rest = ""
        elif rest.startswith(DIRECTIVE_PREFIX):
            rest = rest[len(DIRECTIVE_PREFIX):].strip()
        return rest, "fork"
    boot = CHILD_BOOTSTRAP_RE.match(text)
    if boot:
        return text[boot.end():].strip(), "bootstrap"
    # A slash command the user ran, its output, and the caveat the harness puts before them.
    m = LOCAL_COMMAND_RE.match(text)
    if m:
        return ("%s %s" % (m.group(1).strip(), (m.group(2) or "").strip())).strip(), "command"
    m = LOCAL_OUTPUT_RE.match(text)
    if m:
        return m.group(2).strip(), "command"
    if LOCAL_CAVEAT_RE.match(text):
        return "", "caveat"
    return text, None


def source_of(node, text, origin, is_meta, command_mode):
    """Who a user-role turn came from, as (source, msgs, residue).

    `origin` is the record's `origin`, or `attachment.origin` for a queued message. Text the
    user typed has `origin.kind == "human"`, and stays the user's when it quotes an agent's
    message block. A task notification has `origin.kind == "task-notification"`; an older
    queued one has only `commandMode: "task-notification"`. A peer's message has
    `origin.kind == "peer"` and `isMeta: true` (so shortening every isMeta record would hide it),
    with its words in an `<agent-message>` or `<cross-session-message>` block. A fork's
    coordinator has `origin.kind == "coordinator"` and no block. A teammate's message has neither
    `origin` nor `isMeta` and is otherwise identical to typed text, so only its parsed
    `<teammate-message>` blocks identify it. Blocks are not parsed in a compaction summary or in
    text the harness added without a sender (such as a skill's contents), since those quote them.
    Any other user-role text is `meta` when it has `isMeta` (text the harness added) and `sys`
    otherwise (interrupt markers and other text the harness inserts), so it is not shown as the
    user's.
    """
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind == "human":
        return "user", None, None
    if kind == "task-notification" or command_mode == "task-notification":
        return "task", None, None
    if kind in ("peer", "coordinator") or not (kind or is_meta or node.get("isCompactSummary")):
        msgs, residue = parse_messages(text)
        if msgs:
            sender_task = origin.get("senderTaskId") if kind == "peer" else None
            if sender_task and len(msgs) == 1 and msgs[0]["from"] != sender_task:
                msgs[0]["agent"] = sender_task
            return "team", msgs, residue
        if kind in ("peer", "coordinator"):
            sender = ("coordinator" if kind == "coordinator"
                      else origin.get("name") or origin.get("from") or "?")
            m = {"from": sender}
            if text:
                m["t"] = text
            return "team", [m], None
    if is_meta:
        return "meta", None, None
    return "sys", None, None


def clip(v, cap):
    """`v` with every string cut to `cap` characters; a `cap` of 0 keeps them whole."""
    if cap <= 0:
        return v
    if isinstance(v, str):
        return v if len(v) <= cap else v[:cap] + "… [+%d chars]" % (len(v) - cap)
    if isinstance(v, list):
        return [clip(x, cap) for x in v]
    if isinstance(v, dict):
        return {k: clip(x, cap) for k, x in v.items()}
    return v


def describe_call(inp):
    """A tool call in one line: its `description` input, or else its arguments as key=value
    pairs on one line, cut to DESCR_WIDTH characters."""
    if isinstance(inp, dict):
        d = inp.get("description")
        if isinstance(d, str) and d.strip():
            return " ".join(d.split())
        # String arguments first: they name what the call is about (a path, a pattern, a
        # command), where flags and counts say how.
        ordered = ([(k, v) for k, v in inp.items() if isinstance(v, str)]
                   + [(k, v) for k, v in inp.items() if not isinstance(v, str)])
        args = " ".join("%s=%s" % (k, v if isinstance(v, str)
                                   else json.dumps(v, ensure_ascii=False, separators=(",", ":")))
                        for k, v in ordered)
    else:
        args = json.dumps(inp, ensure_ascii=False, separators=(",", ":"))
    args = " ".join(args.split())
    return args if len(args) <= DESCR_WIDTH else args[:DESCR_WIDTH - 1] + "…"


def result_text(content):
    """A tool_result's content as text: its text blocks joined, an image as [image]."""
    if isinstance(content, str):
        return SR.sub("", content).strip()
    parts = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and isinstance(b.get("text"), str):
            parts.append(SR.sub("", b["text"]).strip())
        elif b.get("type") == "image":
            parts.append("[image]")
    return "\n".join(p for p in parts if p)


def tool_results(records):
    """Each tool_use id's result among `records`, as {"text", "err"}; when several records
    answer the same id, the last one's."""
    found = {}
    for o in records:
        msg = o.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
                found[b["tool_use_id"]] = {"text": result_text(b.get("content")),
                                           "err": bool(b.get("is_error"))}
    return found


# ---- intervals ------------------------------------------------------------------------------

def starts_interval(rec):
    """Whether a record starts an interval: a compact_boundary; the marker that stands in for the
    boundary of a repaired compaction; or a summary written without a boundary before it, that
    is, a user record with a null parentUuid that is a compaction summary or names the record
    before it in logicalParentUuid. pseudocompact.py writes a fork's pseudocompaction that way,
    since a boundary would cut off the conversation the fork inherited."""
    if is_boundary(rec):
        return True
    if rec.get("type") == "system" and rec.get("subtype") == "preserved-tail-repair":
        return True
    return (rec.get("type") == "user" and rec.get("parentUuid") is None
            and bool(rec.get("isCompactSummary") or rec.get("logicalParentUuid")))


def pseudo_summary(rec):
    """A summary /pseudocompact wrote, as {"line", "head", "body"}, or None. It is a user
    message whose text starts with MARKER and whose second line is a head record."""
    if rec is None or rec.get("type") != "user":
        return None
    text = content_text(rec)
    if not text.startswith(MARKER):
        return None
    lines = text.split("\n")
    try:
        head = json.loads(lines[1]) if len(lines) > 1 else None
    except ValueError:
        return None
    if not (isinstance(head, dict) and head.get("r") == "head"
            and head.get("pseudocompact") in ("reingest", "truncate")):
        return None
    return {"line": lines[0], "head": head, "body": lines[2:]}


def split_intervals(path, by_uuid):
    """The conversation, first message first, cut where each interval starts. Each interval
    has its records, the uuid of its first record (`start`, which names it in every rendering and
    in the `holds` list of a pseudocompaction summary), what opened it (`opened`), its summary
    (`head`, which is not among the records when the compaction was repaired) and, when
    /pseudocompact wrote that summary, the parsed summary (`pseudocompact`)."""
    intervals = []
    for o in path:
        if not intervals or starts_interval(o):
            intervals.append({"k": len(intervals) + 1, "start": o.get("uuid"), "records": [],
                              "head": None, "head_pos": None, "pseudocompact": None,
                              "opened": "session start"})
        intervals[-1]["records"].append(o)
    for iv in intervals:
        first = iv["records"][0]
        stamps = [o.get("timestamp") for o in iv["records"] if o.get("timestamp")]
        iv["from"], iv["to"] = (stamps[0], stamps[-1]) if stamps else ("", "")
        if not starts_interval(first):
            continue
        if first.get("type") == "user":
            iv["head"], iv["head_pos"], iv["opened"] = first, 0, "compaction"
            written = pseudo_summary(first)
            if written is not None:
                iv["pseudocompact"] = written
                iv["opened"] = ("pseudocompaction" if written["head"]["pseudocompact"] == "reingest"
                                else "pseudocompaction --truncate")
            continue
        if first.get("subtype") == "preserved-tail-repair":
            boundary = by_uuid.get(first["repair"]["boundary"]) or {}
            head = by_uuid.get(first["repair"].get("summary") or "")
            iv["head"], iv["head_pos"] = head, 0
        else:
            boundary = first
            pos = next((n for n, o in enumerate(iv["records"]) if n > 0 and o.get("type") == "user"),
                       None)
            head = iv["records"][pos] if pos is not None else None
            if head is not None and (head.get("isCompactSummary") or pseudo_summary(head)):
                iv["head"], iv["head_pos"] = head, pos
        written = pseudo_summary(iv["head"])
        if written is not None:
            iv["pseudocompact"] = written
            iv["opened"] = ("pseudocompaction" if written["head"]["pseudocompact"] == "reingest"
                            else "pseudocompaction --truncate")
        else:
            trigger = (boundary.get("compactMetadata") or {}).get("trigger")
            iv["opened"] = "compaction (%s)" % trigger if trigger else "compaction"
    return intervals


def contained_intervals(iv, k_of):
    """The numbers of the intervals that the pseudocompaction summary at the head of `iv`
    contains, read from its `holds` list."""
    written = iv["pseudocompact"]
    if written is None or written["head"].get("pseudocompact") != "reingest":
        return set()
    return {k_of[s] for s in written["head"].get("holds", []) if s in k_of}


def select_intervals(intervals, words, ranges, live_in_context):
    """Returns (rendered, contained_in): the numbers of the intervals to render, and, for each
    interval that is not rendered but is contained in the pseudocompaction that opens a rendered
    interval or the reader's context, the number of the interval that pseudocompaction opened.

    `missing` adds, newest first, each interval that is not covered yet. The intervals that are
    rendered or in the reader's context are covered, and so are the intervals contained in the
    pseudocompaction at the start of a covered interval. A summary's `holds` also lists what it
    copied from earlier summaries, so one pseudocompaction covers the whole series of
    pseudocompactions before it. The reader's context is the live interval when
    `live_in_context` (a conversation reading itself back), and empty otherwise."""
    n = len(intervals)
    k_of = {iv["start"]: iv["k"] for iv in intervals}
    for first, last in ranges:
        if last > n:
            raise ValueError("interval %d does not exist; the conversation has %d interval%s"
                             % (last, n, "" if n == 1 else "s"))
    rendered = set()
    for first, last in ranges:
        rendered.update(range(first, last + 1))
    if "all" in words:
        rendered.update(range(1, n + 1))
    if "live" in words:
        rendered.add(n)
    in_context = {n} if live_in_context else set()
    if "missing" in words:
        covered = rendered | in_context
        for k in list(covered):
            covered |= contained_intervals(intervals[k - 1], k_of)
        for k in range(n, 0, -1):
            if k not in covered:
                rendered.add(k)
                covered.add(k)
                covered |= contained_intervals(intervals[k - 1], k_of)
    contained_in = {}
    for k in sorted(rendered | in_context, reverse=True):
        for j in sorted(contained_intervals(intervals[k - 1], k_of)):
            if j not in rendered and j not in contained_in:
                contained_in[j] = k
    return rendered, contained_in


def limit_intervals(intervals, renderer, rendered, contained_in, last=None, budget=None, keep=()):
    """The newest of the intervals that are rendered or contained in a pseudocompaction, within
    `last` intervals and `budget` tokens: (rendered, contained_in, kept). Each interval is
    measured as it renders under the renderer's topics, so narrower topics fit more of them. The
    intervals kept are consecutive: counting stops at the first interval past a limit. An
    interval in `keep` stays whatever its size."""
    included = sorted(set(rendered) | set(contained_in), reverse=True)
    total, kept = 0, set()
    for k in included:
        iv = intervals[k - 1]
        size = (renderer.size(iv) if k in rendered else
                renderer.summary_sizes(intervals[contained_in[k] - 1]).get(iv["start"], 0))
        over = ((last is not None and len(kept) >= last)
                or (budget is not None and (total + size) // 4 > budget))
        if over and k not in keep:
            break
        kept.add(k)
        total += size
    return ({k for k in rendered if k in kept}, {k: c for k, c in contained_in.items() if k in kept},
            kept)


def interval_marker(iv):
    return {"r": "interval", "k": iv["k"], "start": iv["start"], "opened": iv["opened"],
            "from": iv["from"], "to": iv["to"]}


# ---- rendering ------------------------------------------------------------------------------

# Stands in, among an interval's own records, for the records copied from its /pseudocompact
# summary, which assemble() puts in its place.
SUMMARY_RECORDS = object()


class Renderer:
    """Renders intervals of one conversation under one set of topics."""

    def __init__(self, path, breaks, by_uuid, topics, cap, meta):
        self.topics, self.cap, self.meta = topics, cap, meta
        self.by_uuid = by_uuid
        self.break_at = {b["at"]: b for b in breaks}
        self.on_path = {o.get("uuid") for o in path}
        # A response's records by its message id. When a response makes several tool calls,
        # Claude Code links each result to its own call, so the parent links from the newest
        # message pass through only some of the response's records.
        self.by_message = collections.defaultdict(list)
        for o in by_uuid.values():
            mid = (o.get("message") or {}).get("id") if o.get("type") == "assistant" else None
            if isinstance(mid, str) and mid:
                self.by_message[mid].append(o)
        self.rendered_messages = set()
        off_path = [o for o in by_uuid.values() if o.get("uuid") not in self.on_path]
        self.results = tool_results(off_path + list(path)) if "tool-results" in topics else {}
        self.tools = collections.Counter()
        self.cache = {}

    def response_of(self, o):
        """The records of `o`'s response, in file order: those on the path, and those whose
        parent is on the path or is another record of the response. Only the first call for a
        response returns them, and later calls return []. A record without a message id is a
        response of its own."""
        mid = (o.get("message") or {}).get("id")
        if not isinstance(mid, str) or not mid:
            return [o]
        if mid in self.rendered_messages:
            return []
        self.rendered_messages.add(mid)
        members = {r.get("uuid") for r in self.by_message.get(mid, [])}
        return [r for r in self.by_message.get(mid, [o])
                if r.get("uuid") in self.on_path
                or r.get("parentUuid") in self.on_path or r.get("parentUuid") in members]

    def call_entry(self, block):
        entry = {"n": block.get("name", "?")}
        inp = block.get("input", {})
        if "tool-calls" in self.topics:
            entry["id"] = block.get("id")
            entry["in"] = clip(inp, self.cap)
        elif "tool-call-descr" in self.topics:
            entry["d"] = describe_call(inp)
        if "tool-results" in self.topics:
            found = self.results.get(block.get("id"))
            if found is not None:
                entry["out"] = clip(found["text"], self.cap)
                if found["err"]:
                    entry["err"] = True
        return entry

    def turn(self, o):
        """The records one transcript record renders to, in order; a tool call comes back as
        ("call", entry) for the caller to gather into a calls record."""
        found = turn_of(o)
        if found is None:
            return []  # ai-title / file-history-snapshot / mode / other attachments / etc.
        role, content, origin, is_meta, command_mode = found
        if role == "assistant":
            out, blocks = [], []
            for record in self.response_of(o):
                part = (record.get("message") or {}).get("content")
                blocks += ([{"type": "text", "text": part}] if isinstance(part, str)
                           else part if isinstance(part, list) else [])
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text" and "assistant" in self.topics:
                    t = SR.sub("", b.get("text") or "").strip()
                    if t:
                        out.append({"r": "asst", "t": t})
                elif bt == "thinking" and "thinking" in self.topics:
                    t = (b.get("thinking") or "").strip()
                    if t:
                        out.append({"r": "think", "t": t})
                elif bt == "tool_use":
                    self.tools[b.get("name", "?")] += 1
                    if any(t in self.topics for t in TOOL_TOPICS):
                        out.append(("call", self.call_entry(b)))
            return out
        if "user" not in self.topics:
            return []
        texts = []
        if isinstance(content, str):
            t = SR.sub("", content).strip()
            if t:
                texts.append(t)
        elif isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text":
                    t = SR.sub("", b.get("text") or "").strip()
                    if t:
                        texts.append(t)
        body = "\n".join(texts)
        if not body:
            return []
        body, framing = unwrap(body)
        if framing == "caveat":
            return []
        if framing == "command":
            return [{"r": "sys", "t": body}] if body else []
        if framing in FRAMING_STUBS:
            out = [{"r": "meta", "t": FRAMING_STUBS[framing]}]
            if body:
                out.append({"r": "team", "msgs": [{"from": "parent", "t": body}]})
            return out
        src, team, residue = source_of(o, body, origin, is_meta, command_mode)
        # Text the harness adds (isMeta, with no sender) comes in ordinary text blocks; it is
        # shortened or dropped here, where the record is rendered. The sender decides, not
        # isMeta alone: a peer's message is isMeta too. One-liners such as [Image: ...] stay
        # whole, since the shortened form would be longer.
        if src == "meta" and self.meta != "keep" and not ("\n" not in body and len(body) <= 120):
            if self.meta == "drop":
                return []
            body = meta_stub(body, o)
        rec = {"r": src}
        if command_mode is not None or framing == "mid-turn":
            rec["queued"] = True
        if src == "team":
            rec["msgs"] = team
            if residue:
                rec["t"] = residue
        elif src == "task" and parse_task(body):
            rec.update(parse_task(body))
        else:
            rec["t"] = body
        return [rec]

    def own(self, iv):
        """The interval's own records: its summary and turns, with SUMMARY_RECORDS where the
        records of a /pseudocompact summary go. Cached per interval."""
        if iv["k"] in self.cache:
            return self.cache[iv["k"]]
        out, calls = [], []

        def put(rec):
            if calls:
                out.append({"r": "calls", "x": list(calls)})
                calls.clear()
            if rec is not None:
                out.append(rec)

        head = iv["head"]
        for n, o in enumerate(iv["records"]):
            brk = self.break_at.get(o.get("uuid"))
            if brk:
                put({"r": "break", "t": break_note(brk)})
            if n == iv["head_pos"] and head is not None:
                written = iv["pseudocompact"]
                if written is not None and written["head"].get("pseudocompact") == "reingest":
                    put(SUMMARY_RECORDS)
                elif written is not None:
                    put({"r": "summary", "t": written["line"]})
                else:
                    put({"r": "summary", "t": SR.sub("", content_text(head)).strip()})
            if o is head:
                continue
            for rec in self.turn(o):
                if isinstance(rec, tuple):
                    calls.append(rec[1])
                else:
                    put(rec)
        put(None)
        self.cache[iv["k"]] = out
        return out

    def summary_records(self, iv, rendered_starts, k_of, kept_starts=None):
        """A /pseudocompact summary's records under the current topics, less the parts for
        intervals that are rendered from the transcript in this rendering and, when
        `kept_starts` is given, for intervals outside it."""
        written = iv["pseudocompact"]
        wanted = lambda s: s not in rendered_starts and (kept_starts is None or s in kept_starts)
        holds = sorted(k_of[s] for s in written["head"].get("holds", []) if s in k_of and wanted(s))
        out = [{"r": "copied", "at": iv["from"], "holds": holds}]
        keep = True
        for line in written["body"]:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                rec = {"r": "sys", "t": line}
            if not isinstance(rec, dict):
                continue
            if rec.get("r") == "interval":
                keep = wanted(rec.get("start"))
                if keep:
                    out.append({**rec, "k": k_of.get(rec.get("start"))})
                continue
            if keep and rec.get("r") not in ("copied", "head"):
                rec = self.under_topics(rec)
                if rec is not None:
                    out.append(rec)
        # When this rendering renders every interval the summary contains from the transcript,
        # or leaves them out, only the copied record is left, and it goes too.
        return out if len(out) > 1 else []

    def under_topics(self, rec):
        """A copied record as the current topics have it, or None when they leave it out. A
        copied record has only what its own rendering had, so topics can only take parts away."""
        kind = rec.get("r")
        rec = {k: v for k, v in rec.items() if k != "i"}
        if kind in KIND_TOPIC:
            return rec if KIND_TOPIC[kind] in self.topics else None
        if kind != "calls":
            return rec
        if not any(t in self.topics for t in TOOL_TOPICS):
            return None
        calls = []
        for c in rec.get("x") or []:
            entry = {"n": c.get("n", "?")}
            if "tool-calls" in self.topics:
                entry.update({f: c[f] for f in ("id", "in") if f in c})
                if "in" not in c and "d" in c:
                    entry["d"] = c["d"]
            elif "tool-call-descr" in self.topics:
                if "d" in c:
                    entry["d"] = c["d"]
                elif "in" in c:
                    entry["d"] = describe_call(c["in"])
            if "tool-results" in self.topics:
                entry.update({f: c[f] for f in ("out", "err") if f in c})
            calls.append(entry)
        return {**rec, "x": calls}

    def assemble(self, intervals, rendered, kept=None):
        """The records of the rendered intervals in conversation order, numbered, and each
        interval's (first, last) index in that list. With `kept`, the records copied from
        summaries are only those of the intervals in `kept`."""
        k_of = {iv["start"]: iv["k"] for iv in intervals}
        rendered_starts = {intervals[k - 1]["start"] for k in rendered}
        kept_starts = None if kept is None else {intervals[k - 1]["start"] for k in kept}
        records, spans = [], {}
        for k in sorted(rendered):
            iv = intervals[k - 1]
            first = len(records)
            records.append(interval_marker(iv))
            for rec in self.own(iv):
                if rec is SUMMARY_RECORDS:
                    copied = self.summary_records(iv, rendered_starts, k_of, kept_starts)
                    records.extend(copied)
                    # The copied records end under other intervals' markers, so the interval's
                    # own records follow under its marker again.
                    if any(r.get("r") == "interval" for r in copied):
                        records.append({**interval_marker(iv), "resumed": True})
                else:
                    records.append(dict(rec))
            spans[k] = (first, len(records) - 1)
        i = 0
        for n, rec in enumerate(records):
            if rec.get("r") in NUMBERED:
                i += 1
                records[n] = {"i": i, **rec}
        return records, spans

    def size(self, iv):
        """The interval's own rendering in bytes as JSONL, without the records it copies."""
        return sum(len(jsonl(rec).encode("utf-8")) for rec in
                   [interval_marker(iv)] + [r for r in self.own(iv) if r is not SUMMARY_RECORDS])

    def summary_sizes(self, iv):
        """For the /pseudocompact summary at the head of `iv`, the size in bytes of its records
        for each interval they belong to, keyed by the interval's start (None for records before
        the summary's first interval marker)."""
        sizes, start = collections.Counter(), None
        written = iv["pseudocompact"]
        if written is None or written["head"].get("pseudocompact") != "reingest":
            return sizes
        for rec in self.summary_records(iv, set(), {}):
            if rec.get("r") == "copied":
                continue
            if rec.get("r") == "interval":
                start = rec.get("start")
            sizes[start] += len(jsonl(rec).encode("utf-8"))
        return sizes


def jsonl(rec):
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"


def md(rec):
    """One record as banner-delimited prose."""
    r = rec.get("r")
    if r == "head":
        return ("# transcript (%s)\n# Source: %s\n# Topics: %s\n\n"
                % (rec.get("note", ""), rec.get("src", ""), ", ".join(rec.get("topics", []))))
    if r == "interval" and rec.get("resumed"):
        return "== interval %s resumes\n\n" % rec.get("k")
    if r == "interval":
        return ("=" * 70 + "\n== interval %s, opened by %s, %s to %s\n" % (
            rec.get("k"), rec.get("opened"), rec.get("from"), rec.get("to")) + "=" * 70 + "\n\n")
    if r == "copied":
        return ("~~~ copied from the pseudocompaction of %s: intervals %s\n\n"
                % (rec.get("at"), ", ".join(str(k) for k in rec.get("holds", [])) or "(none left)"))
    if r == "break":
        return "!" * 70 + "\n[[" + rec.get("t", "") + "]]\n" + "!" * 70 + "\n\n"
    lines = []
    if r == "team":
        for m in rec.get("msgs", []):
            who = m["from"] + (" (%s)" % m["summary"] if m.get("summary") else "")
            if "idle" in m:
                lines.append("<%s> idle: %s%s" % (who, m["idle"], " | " + m["why"] if m.get("why")
                                                  else ""))
            else:
                lines.append("<%s>\n%s" % (who, m.get("t", "")))
        if rec.get("t"):
            lines.append(rec["t"])
    elif r == "task":
        lines.append("task %s [%s] %s\n%s" % (rec.get("task", "?"), rec.get("status", "?"),
                                              rec.get("summary", ""), rec.get("result", "")))
    elif r == "calls":
        for c in rec.get("x", []):
            what = c.get("d") if "d" in c else json.dumps(c.get("in", {}), ensure_ascii=False)
            lines.append("  %s: %s" % (c.get("n"), what))
            if "out" in c:
                lines.append("    -> %s%s" % ("ERROR " if c.get("err") else "", c["out"]))
    elif "t" in rec:
        lines.append(rec["t"])
    return "--- [%03d] %s%s\n%s\n\n" % (rec.get("i", 0), r, " queued" if rec.get("queued") else "",
                                        "\n".join(lines))


# ---- reports --------------------------------------------------------------------------------

def ktok(nbytes):
    """A byte count as estimated tokens, four bytes to a token: `~42k`, `~3.1k`."""
    tokens = nbytes / 4000
    return "~%dk" % round(tokens) if tokens >= 10 else "~%.1fk" % tokens


def localtime(ts):
    try:
        return (datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                .strftime("%m-%d %H:%M"))
    except Exception:
        return ts or "?"


def fork_point(reference):
    """The parent session's message at which a fork's inherited conversation ends: the
    fork-context-ref's parentLastUuid, looked up in the parent's transcript; None when it is not
    there."""
    session, last = reference.get("parentSessionId"), reference.get("parentLastUuid")
    if not session or not last:
        return None
    try:
        parent = resolve_transcript(session)
    except ValueError:
        return None
    needle = '"%s"' % last
    with open(parent, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if needle not in line:
                continue
            try:
                found = [r for r in records(line.strip()) if r.get("uuid") == last]
            except ValueError:
                continue
            if found:
                return found[0]
    return None


def walk(objs, scope="main", agent_id=None):
    """The conversation of a scope: (path, breaks, belongs, sidechain agent, fork reference,
    number of fork references)."""
    if scope == "main":
        path, breaks = active_path(objs)
        return path, breaks, (lambda o: not o.get("isSidechain")), None, None, 0
    path, breaks, agent, reference, count = sidechain_path(objs, agent_id)
    return (path, breaks, (lambda o: o.get("isSidechain") and o.get("agentId") == agent),
            agent, reference, count)


def coverage_lines(objs, path, breaks, belongs):
    """The report's lines as (gaps, repairs), each empty when there is nothing to report. The
    gaps say where the rendering lacks part of the conversation: a message whose parent was never
    written, a parent link that leads to a later message, a compaction that the parent links do
    not reach. Without them, the INTERVALS table would describe less than the whole file without
    saying so. The repairs list the compactions whose parent links loop back to them, and where
    the rendering placed their kept messages."""
    on_path = {o.get("uuid") for o in path}
    real = [s for s in breaks if s["why"] in ("missing", "cycle")]
    repaired = [s["repair"] for s in breaks if s["why"] == "preserved-tail"]
    repaired_bounds = {r["boundary"] for r in repaired}
    unreached = [o for o in objs if belongs(o) and starts_interval(o)
                 and not str(o.get("uuid", "")).startswith(GHOST_PREFIX)
                 and o.get("uuid") not in on_path and o.get("uuid") not in repaired_bounds]
    gaps = []
    for s in real:
        if s["why"] == "cycle":
            line = ("  At %s, a message names as its parent %s, a message that comes after it, so "
                    "the rendering starts there" % (localtime(s["ts"]), s["missing"][:8]))
            if s["orphaned"]:
                line += ("; %s written before it %s not in the rendering"
                         % (plural(s["orphaned"], "message"),
                            "is" if s["orphaned"] == 1 else "are"))
            gaps.append(line + ".")
        elif s["bridged"]:
            gaps.append("  At %s, a message names a parent, %s, that was never written. The "
                        "rendering goes on from the newest message written before it, at %s; the "
                        "two may not have followed each other."
                        % (localtime(s["ts"]), s["missing"][:8], localtime(s["to_ts"])))
        else:
            gaps.append("  At %s, the rendering starts with a message whose parent, %s, was never "
                        "written." % (localtime(s["ts"]), s["missing"][:8]))
    if unreached:
        one = len(unreached) == 1
        gaps.append("  %s not in the rendering, and neither is the conversation before %s:"
                    % (plural(len(unreached), "compaction") + (" is" if one else " are"),
                       "it" if one else "them"))
        for o in unreached:
            gaps.append("      %s, %s %s" % (localtime(o.get("timestamp") or ""),
                                             "boundary" if is_boundary(o) else "summary",
                                             str(o.get("uuid"))[:8]))
    if gaps:
        gaps.insert(0, "Gaps in the rendering:")
    repairs = []
    if repaired:
        repairs.append("Repaired %s whose parent links loop back to %s:"
                       % (plural(len(repaired), "compaction"),
                          "it" if len(repaired) == 1 else "them"))
        for r in repaired:
            repairs.append("  %s, boundary %s: %s, placed after %s, %s"
                           % (localtime(r["ts"]), r["boundary"][:8],
                              plural(r["count"], "kept message"), r["predecessor"][:8],
                              "which the first of them names as its parent" if r["recorded"]
                              else "chosen by its position in the file"))
    return gaps, repairs


def plural(n, noun):
    """`1 message` or `3 messages`."""
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def status_of(k, n, rendered, contained_in, live_in_context, limited=()):
    if k in rendered:
        return "rendered"
    if k in contained_in:
        return "contained in the pseudocompaction that opened interval %d" % contained_in[k]
    if live_in_context and k == n:
        return "live: already in your context"
    if k in limited:
        return "left out by the size limit"
    return "left out"


def interval_table(intervals, renderer, rendered, contained_in, live_in_context, where=None,
                   limited=()):
    """The INTERVALS table, one line per interval; `where` maps a rendered interval to the
    place in the output it occupies, and `limited` names the intervals a size limit left out."""
    n = len(intervals)
    rows = ["  %2s  %-28s  %-11s  %-11s  %9s  %s" % ("k", "opened by", "from", "to", "size",
                                                    "status")]
    for iv in intervals:
        k = iv["k"]
        status = status_of(k, n, rendered, contained_in, live_in_context, limited)
        if where and k in where:
            status += ": " + where[k]
        rows.append("  %2d  %-28s  %-11s  %-11s  %9s  %s"
                    % (k, iv["opened"], localtime(iv["from"]),
                       "now" if k == n else localtime(iv["to"]),
                       ktok(renderer.size(iv)) + " tok", status))
    return rows


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("jsonl", help="the session or worker transcript, or a session id")
    ap.add_argument("out", help="output path")
    ap.add_argument("--scope", choices=("main", "sidechain"), default="main",
                    help="main: the main conversation; sidechain: one worker's own records")
    ap.add_argument("--agent-id",
                    help="the worker's agent id, needed only when the transcript has several workers")
    ap.add_argument("--topics", default=",".join(DEFAULT_TOPICS),
                    help="what to render, comma-separated: %s, or all (default: %s)"
                         % (", ".join(TOPICS), ",".join(DEFAULT_TOPICS)))
    ap.add_argument("--intervals",
                    help="which intervals to render: missing, live, all, numbers and ranges "
                         "(default: missing for --scope main, missing,live for --scope sidechain)")
    ap.add_argument("--last", type=int, metavar="N",
                    help="keep only the newest N of the selected intervals")
    ap.add_argument("--budget", type=int, metavar="TOKENS",
                    help="keep only the newest of the selected intervals that fit in TOKENS")
    ap.add_argument("--cap", type=int, default=300,
                    help="cut tool inputs and results to N characters; 0 keeps them whole")
    ap.add_argument("--meta", choices=("stub", "drop", "keep"), default="stub",
                    help="text the harness adds as a user message (a skill's contents, caveats): "
                         "shorten it to its first line (default), drop it, or keep it whole")
    ap.add_argument("--format", choices=("jsonl", "md"), default="jsonl",
                    help="jsonl (default): one record per line; md: the same records as prose "
                         "under banners")
    a = ap.parse_args()
    if a.scope == "main" and a.agent_id:
        ap.error("--agent-id is valid only with --scope sidechain")
    try:
        topics = parse_topics(a.topics)
        # The main conversation is read back by itself, and the live interval is in its
        # context; a worker's records are read by a successor, which has none of them.
        words, ranges = parse_intervals(a.intervals or ("missing" if a.scope == "main"
                                                        else "missing,live"))
        source = resolve_transcript(a.jsonl)
    except ValueError as error:
        ap.error(str(error))

    objs, skipped = load(source)
    for n in skipped:
        print("note: line %d is not JSON and was skipped, as when a killed process left it "
              "unfinished" % n)
    try:
        path, breaks, belongs, agent, reference, reference_count = walk(objs, a.scope, a.agent_id)
    except ValueError as error:
        ap.error(str(error))
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    intervals = split_intervals(path, by_uuid)
    if not intervals:
        ap.error("%s does not contain a user or assistant message to render" % source)
    try:
        rendered, contained_in = select_intervals(intervals, words, ranges, live_in_context=True)
    except ValueError as error:
        ap.error(str(error))
    renderer = Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    if a.last is not None and a.last < 1:
        ap.error("--last takes a number of intervals from 1 up")
    kept, limited = None, set()
    if a.last is not None or a.budget is not None:
        before = rendered | set(contained_in)
        rendered, contained_in, kept = limit_intervals(intervals, renderer, rendered, contained_in,
                                                     a.last, a.budget)
        limited = before - kept
    records, spans = renderer.assemble(intervals, rendered, kept)

    head = {"r": "head", "scope": a.scope, "src": source, "topics": list(topics),
            "intervals": sorted(rendered), "of": len(intervals),
            "note": ("the main conversation" if a.scope == "main"
                     else "the worker's own records; the conversation it inherited is left out")}
    if agent:
        head["agent"] = agent
    point = fork_point(reference) if reference else None
    if reference:
        head["fork"] = {"parentSessionId": reference.get("parentSessionId"),
                        "parentLastUuid": reference.get("parentLastUuid")}
        if point is not None:
            head["fork"]["at"] = point.get("timestamp")
            gist = " ".join(SR.sub("", content_text(point)).split())
            if not gist:
                content = (point.get("message") or {}).get("content")
                names = [b.get("name", "?") for b in content if isinstance(b, dict)
                         and b.get("type") == "tool_use"] if isinstance(content, list) else []
                gist = "tool call%s %s" % ("" if len(names) == 1 else "s", ", ".join(names)) if names else ""
            if gist:
                head["fork"]["after"] = gist[:100] + ("…" if len(gist) > 100 else "")
            head["note"] = ("The worker's own records. It inherited the parent session's "
                            "conversation up to %s, which is left out here; a fork of the parent "
                            "made later has that conversation and the parent's turns after it, "
                            "which this worker did not see." % point.get("timestamp"))
    if "tool-calls" in topics or "tool-results" in topics:
        head["tools"] = ("tool inputs and results are cut to %d characters; search src for the "
                         "call's id to read them whole" % a.cap if a.cap > 0 else
                         "tool inputs and results are whole")
    write = jsonl if a.format == "jsonl" else md
    line_of, nbytes, line = [], 0, 1
    with open(a.out, "w", encoding="utf-8") as f:
        for rec in [head] + records:
            text = write(rec)
            line_of.append(line)
            f.write(text)
            line += text.count("\n")
            nbytes += len(text.encode("utf-8"))
    last_line = line - 1

    print("scope=%s  topics=%s  intervals %s of %d  records=%d  ->  %s"
          % (a.scope, ",".join(topics), ",".join(str(k) for k in sorted(rendered)) or "none",
             len(intervals), sum(1 for r in records if r.get("r") in NUMBERED), a.out))
    if renderer.tools:
        print("tool calls:", ", ".join("%s=%d" % kv for kv in renderer.tools.most_common()))
    if a.scope == "sidechain":
        print("sidechain agent=%s" % agent)
        if reference:
            print("fork point: the parent session %s, up to message %s%s"
                  % (reference.get("parentSessionId") or "?", reference.get("parentLastUuid") or "?",
                     " at %s" % localtime(point.get("timestamp") or "") if point else
                     ", which is not in a transcript under %s" % PROJECTS_DIR))
            if reference_count > 1:
                print("%d fork-context-ref records name this agent; the last one applies, as "
                      "on a resume" % reference_count)
        else:
            print("fork point: none; a general-purpose worker starts with its own brief")
    gaps, repairs = coverage_lines(objs, path, breaks, belongs)
    for text in gaps + repairs:
        print(text)

    # Each rendered interval's place in the output: its lines (the head record is line 1),
    # and its size, which says what reading it costs.
    where = {}
    for k, (first, last) in spans.items():
        lo = line_of[first + 1]
        hi = line_of[last + 2] - 1 if last + 2 < len(line_of) else last_line
        size = sum(len(write(r).encode("utf-8")) for r in records[first:last + 1])
        where[k] = "lines %d-%d, %s tok" % (lo, hi, ktok(size))
    print()
    print("INTERVALS (%d; size excludes the records copied from a pseudocompaction):"
          % len(intervals))
    for text in interval_table(intervals, renderer, rendered, contained_in, True, where, limited):
        print(text)
    print("  output: %d lines, %s tok" % (last_line, ktok(nbytes)))


if __name__ == "__main__":
    main()
