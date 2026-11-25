#!/usr/bin/env python3
"""Render the conversation in a Claude Code transcript, for reading it back.

The script follows each message's parent link from the newest message back to the first, so it
renders the conversation as it went on, without the branches it left, such as an edited prompt
or a retried response. `--scope main` renders a main session's transcript, and `--scope
sidechain` a worker's transcript, which holds that worker's own records. The transcript of a fork
of the main session does not contain the conversation the fork inherited: its `fork-context-ref`
record names the parent's last message in that conversation, and the report shows that message.

The conversation is cut into intervals at its compactions. Interval 1 runs from the first message
to the first compaction; the live interval runs from the last compaction to the newest message.
`--intervals` picks which intervals to render, and `--topics` what to render of them.

A summary that /pseudocompact wrote contains the intervals it rendered, and its head record lists
them. A rendering that includes such a summary copies the summary's records, with their interval
markers, instead of rendering those intervals from the transcript. An interval that is also
selected on its own is rendered from the transcript, and its copy is left out. The default,
`missing`, renders the intervals that are neither the live interval nor contained in such a
summary; the live interval is already in the reader's context.

When a message names a parent that was never written, which happens when a process is killed, the
script goes on from the newest message written before it, and says so in the report and in the
rendering. Claude Code writes most messages delivered while a turn is running as `attachment`
records of type `queued_command`, not as user messages. In a worker's transcript, a message from
the user or the coordinator can also be a user message that starts with "The user sent a new
message while you were working:" or "The coordinator sent a message while you were working:".
Both render like other messages, marked `queued: true`. `<system-reminder>` blocks are removed.

Output is JSONL by default, one record per line:
    {"r": "head", "scope": "main", "topics": [...], "intervals": [3, 4], ...}
    {"r": "interval", "k": 3, "start": "<uuid>", "opened": "compaction (auto)", ...}
    {"i": 1203, "r": "user", "t": "..."}
    {"i": 1207, "r": "team", "msgs": [{"from": "cli-ux", "idle": "available"}]}
    {"i": 1210, "r": "asst", "t": "..."}
    {"r": "calls", "x": [{"i": 1211, "n": "Bash", "d": "List the skills repo"}]}
`r` says what a record is: user (typed by the user), team (a message from another agent: a
teammate, a peer session or subagent, or a fork's coordinator), task (a task notification), meta
(text the harness adds, by default shortened to its first line), sys (other user-role text, such
as interrupt markers, slash commands and their output, and a worker's brief), fork (where a
forked worker started, at the harness's fork boilerplate: `own: true` marks the fork that started
this transcript's worker and keeps the boilerplate in `t`; a fork record without it is an earlier
fork, copied with the records of the worker this one was forked from, and the records before the
own fork record are that worker's conversation), asst (the model's text), think (its thinking),
calls (the tool calls of one response, with their results when asked for), summary (a
compaction's summary), interval (where an interval starts), copied (where
the records copied from a /pseudocompact summary start), break (where a record's parent link
could not be followed as recorded, and what the rendering did instead). `queued: true` marks a
message that arrived while a turn was running. `--format md` writes the records as plain text,
each under a banner line.

`i` is the number of the transcript line that holds a record, and in a calls record each call
has the `i` of its tool_use. It is the same in every rendering of the transcript, whatever the
topics, the intervals or the format, and `sed -n '<i>p' <transcript>` prints that record.

Topics, `--topics` (comma-separated, or `all`; default user,assistant,tool-call-descr):
    user             the user role's text: typed prompts, other agents' messages, task
                     notifications, text the harness adds (shortened, see --meta), interrupt
                     markers
    assistant        the model's text
    thinking         the model's thinking, where the transcript kept its text
    tool-calls       each call's name, id and input, string values cut to --cap characters
    tool-call-descr  each call's name and its `description` input; for a call without one, its
                     arguments on one line, cut to 80 characters
    tool-results     each call's result, cut to --cap characters
When both tool-calls and tool-call-descr are given, tool-calls applies: the full input includes
the description.

Text the harness adds as a user message is an `isMeta: true` user record without a sender, such
as a skill's contents. By default (`--meta stub`) it is shortened to its first line, since a
single skill load can be over a thousand lines; a single line of up to 120 characters stays
whole. `--meta drop` leaves such text out, and `--meta keep` keeps it whole. A peer's message is
`isMeta: true` too, but it has a sender and renders in full as a team record. A local command's
caveat is left out in every mode.

Usage:
    python3 extract.py <SESSION.jsonl | session id | agent-ID.jsonl> <OUT> [--scope main|sidechain]
        [--topics LIST] [--intervals LIST] [--last N] [--budget TOKENS] [--format jsonl|md]
        [--cap 300] [--meta stub|drop|keep]

The transcript is a path, or a transcript's file name under ~/.claude/projects, with or without
.jsonl: a session id, or a worker's agent-ID, which is found in its session's subagents folder.

`--intervals` takes a comma-separated list of `missing`, `live`, `all`, and interval numbers or
ranges (`3`, `2-4`; 1 is the oldest). The default is `missing` for --scope main and
`missing,live` for --scope sidechain, because a worker's records are read by a successor, whose
context does not include them. `--last N` and `--budget TOKENS` keep only the newest of the
selected intervals.

After a summary line, the report on stdout lists the gaps in the rendering, if there are any: a
message whose parent was never written, a loop in the parent links that leaves earlier messages
out, and a compaction whose parent links do not lead to the rendered conversation. Then it lists
the compactions whose parent links loop back to them, and where the rendering placed the messages
each of them kept. The INTERVALS table then gives what opened each interval, when it ran, its
own size and whether it is rendered. The own size counts the interval's own records as JSONL,
without records copied from a pseudocompaction; a rendered interval's status also gives its lines
in the output and their size, copied records included. Sizes are in tokens, BYTES_PER_TOKEN bytes
to a token. The Read tool reads at most 25k tokens per call, so the PAGES list at the end cuts
each rendered interval that is larger than PAGE_TOKENS into line ranges of at most that size, to
read with offset and limit.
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
# The words --intervals takes besides interval numbers and ranges.
INTERVAL_WORDS = ("missing", "live", "all")
TOOL_TOPICS = ("tool-calls", "tool-call-descr", "tool-results")
# The topic that selects each kind of turn record. Any of the tool topics selects a calls record,
# and the records that structure the rendering (head, interval, copied, summary, break) always stay.
KIND_TOPIC = {"user": "user", "team": "user", "task": "user", "meta": "user", "sys": "user",
              "asst": "assistant", "think": "thinking"}
# The kinds of records that render the transcript's messages, which the report counts.
MESSAGE_KINDS = set(KIND_TOPIC) | {"calls", "summary"}
DESCR_WIDTH = 80
# The first characters of a summary /pseudocompact wrote. Its second line is its head record.
MARKER = "[pseudocompact] "
# How many bytes of a rendering make a token, for every size the report gives, for --budget, and
# for /pseudocompact, which fits a summary in the room the context has. Claude Code estimates a
# .jsonl file at 2 characters to a token. The Read tool counts with the API, which finds 2.2 to
# 2.6 bytes to a token in renderings with the default topics and 1.9 to 2.3 in renderings of
# tool results.
BYTES_PER_TOKEN = 2
# The report cuts each rendered interval into pages of at most this many tokens. The Read tool
# reads at most 25k tokens per call, as the API counts them.
PAGE_TOKENS = 20000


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
        raise ValueError("unknown topic%s %s; the topics are %s, or all"
                         % ("" if len(unknown) == 1 else "s", ", ".join(unknown),
                            ", ".join(TOPICS)))
    return tuple(t for t in TOPICS if t in names)


def parse_intervals(text):
    """The --intervals list as (words, ranges): the words missing, live and all, and numbered
    intervals as (first, last) pairs, 1 being the oldest."""
    words, ranges = set(), []
    for item in (t.strip() for t in text.split(",")):
        if not item:
            continue
        if item in INTERVAL_WORDS:
            words.add(item)
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", item)
        if not m:
            raise ValueError("--intervals takes missing, live, all, a number or a range such as "
                             "2-4, not %r" % item)
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        if first < 1:
            raise ValueError("--intervals: %r is not an interval; intervals count from 1" % item)
        if last < first:
            raise ValueError("--intervals range %r is empty: it ends before it starts" % item)
        ranges.append((first, last))
    if not words and not ranges:
        raise ValueError("--intervals is empty")
    return words, ranges


def files_named(name):
    """The files called `name` at any depth under ~/.claude/projects. Linked folders are
    followed, and each folder is read once, however many links lead to it."""
    found, visited = [], set()
    for folder, subfolders, files in os.walk(PROJECTS_DIR, followlinks=True):
        real = os.path.realpath(folder)
        if real in visited:
            subfolders[:] = []
            continue
        visited.add(real)
        if name in files:
            found.append(os.path.join(folder, name))
    return found


def resolve_transcript(arg):
    """The transcript that `arg` identifies. A path to an existing file is returned as given.
    Any other argument is read as a transcript's file name, with or without .jsonl, and looked
    for under ~/.claude/projects: first in the project folders, where a session's <id>.jsonl
    is, and when it is not there, at any depth, where a subagent's agent-<id>.jsonl is. A
    symbolic link and the file it points to are one transcript, returned as the file's own
    path."""
    if os.path.isfile(arg):
        return arg
    if not arg:
        raise ValueError("the transcript's name is empty")
    name = os.path.basename(arg)
    if not name.endswith(".jsonl"):
        name += ".jsonl"

    def transcripts(paths):
        return sorted({os.path.realpath(p) for p in paths if os.path.isfile(p)})

    hits = (transcripts(glob.glob(os.path.join(PROJECTS_DIR, "*", glob.escape(name))))
            or transcripts(files_named(name)))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError("%s was not found: it is not a path to a file, and %s does not contain "
                         "%s at any depth"
                         % (arg, PROJECTS_DIR, "a file of that name" if arg == name else name))
    raise ValueError("%s is the name of %d transcripts; pass one of them as a path: %s"
                     % (name, len(hits), ", ".join(hits)))


DECODER = json.JSONDecoder()


def records(line):
    """The JSON records on one line, in order; normally there is one. Claude Code sometimes
    writes two records on one line without a newline between them, such as a cost-state or
    atis-latch record next to another record. json.loads refuses such a line whole, so this
    function decodes the records one after the other. Raises ValueError when the rest of the line
    is not valid JSON."""
    out, pos = [], 0
    while pos < len(line):
        obj, end = DECODER.raw_decode(line, pos)
        out.append(obj)
        pos = end
        while pos < len(line) and line[pos].isspace():
            pos += 1
    return out


# The key under which load() stores the number of a record's line in the transcript, 1 being the
# first line, as `sed -n` counts them. Claude Code's own keys do not start with an underscore.
LINE = "_line"


def load(path):
    """The transcript's records, and the numbers of the lines that were skipped because they are
    not valid JSON, such as a line cut off when the process writing it was killed. Each record
    has its line number under LINE; the rendering gives it as `i`."""
    objs, skipped = [], []
    with open(path, encoding="utf-8", newline="\n") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                found = records(line)
            except Exception:
                skipped.append(n)
                continue
            for rec in found:
                rec[LINE] = n
            objs.extend(found)
    return objs, skipped


# The subtype of the marker record that stands in for the boundary of a repaired compaction, and
# the start of the marker's uuid, which ends with the boundary's uuid.
REPAIR_SUBTYPE = "preserved-tail-repair"
REPAIR_PREFIX = "repair-"


def edge(rec):
    """The parent link to follow: logicalParentUuid when the record has one, else parentUuid.
    A compaction boundary has a logicalParentUuid and a null parentUuid, and so does the summary
    that pseudocompact.py writes into a fork's transcript, which has no boundary before it."""
    return rec.get("logicalParentUuid") or rec.get("parentUuid")


def is_boundary(rec):
    return rec.get("type") == "system" and rec.get("subtype") == "compact_boundary"


def is_repair_marker(rec):
    return rec.get("type") == "system" and rec.get("subtype") == REPAIR_SUBTYPE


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


def follow_links(start, index):
    """The records reached by following the parent links from `start` through `index`, and
    whether the links lead back to a record already reached."""
    cur, seen, reached = index.get(start), set(), []
    while cur is not None:
        if cur.get("uuid") in seen:
            return reached, True
        seen.add(cur.get("uuid"))
        reached.append(cur)
        ref = edge(cur)
        cur = index.get(ref) if ref else None
    return reached, False


def repair_preserved_tail_cycles(objs, belongs):
    """Repairs the compactions whose parent links loop back to them, as the preserved-tail repair
    (step P of Patch K) in ~/claude-patches/src/d1e.js does; the rule is the paragraph "An in-file
    LPU target is not automatically a valid ancestor" in ~/claude-patches/docs/invariant.md.

    A compaction keeps the last few messages before it verbatim
    (compactMetadata.preservedMessages). It can write them under its new summary while its
    boundary's logicalParentUuid names the last of them:

        boundary --lpu--> last kept -> ... -> first kept -> summary -> boundary

    Following the links from the boundary then goes round this loop and does not reach the
    conversation before the compaction. preservedMessages lists the kept messages in order, so
    this function links them in that order, and links the first of them, through a marker record,
    to the nearest record written before the boundary that is neither a kept message nor a marker.
    It repairs this layout only; walk_path reports any other loop.

    The record is chosen by its position in the file. Each repair records whether the first kept
    message's own record also names that record as its parent (`recorded`). The marker's uuid is
    REPAIR_PREFIX followed by the boundary's uuid; the marker starts the interval that the
    compaction opens, so a pseudocompaction summary lists that uuid in its `holds`.

    Changes `objs`: inserts each marker before its boundary and rewrites the kept messages'
    parent links on every copy of each record. The function looks for the record before the
    boundary, and follows links, only among the records `belongs` selects (`index`). A compaction
    at the start of the file, with no record before its boundary, is not repaired; walk_path
    reports its loop."""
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
        reached, looped = follow_links(tail, index)
        if not looped or not any(r.get("uuid") == b.get("uuid") for r in reached):
            i += 1
            continue
        window = set(uuids)
        pred = next((objs[j]["uuid"] for j in range(i - 1, -1, -1)
                     if objs[j].get("uuid") in index and objs[j]["uuid"] not in window
                     and not is_repair_marker(objs[j])), None)
        if pred is None:
            i += 1
            continue
        marker_uuid = REPAIR_PREFIX + str(b.get("uuid"))
        rep = {"boundary": b.get("uuid"), "ts": b.get("timestamp") or "", "tail": tail,
               "count": len(uuids), "predecessor": pred,
               "recorded": index[head].get("parentUuid") == pred,
               "summary": preserved.get("anchorUuid"), "marker": marker_uuid}
        marker = {"type": "system", "subtype": REPAIR_SUBTYPE, "uuid": marker_uuid,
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
    parent, are chosen among the user and assistant records and the queued messages, so a
    message that arrived after the last answer, such as one the user sent to a worker just before
    it stopped, still counts as the newest. edge() follows logicalParentUuid where a record has
    one, so the links lead on past each compaction.

    First, repair_preserved_tail_cycles repairs the compactions whose parent links loop back to
    them; each repair on the path is returned among the breaks, as kind "preserved-tail", at its
    marker. When a message's parent was never written, the function goes on from the newest
    message written before it and records the place among the breaks. Any other link back to a
    record already on the path is a loop: the function reports it and stops there.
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
        # The recorded links end here. The list of earlier messages is built only at a break,
        # so following a conversation without breaks takes time linear in the file's length.
        here = pos.get(cur.get("uuid"), len(objs))
        earlier = [o for i, o in convo if i < here and o.get("uuid") not in seen]
        brk = {"at": cur.get("uuid"), "ts": cur.get("timestamp") or "", "missing": nxt,
               "earlier": len(earlier), "boundary": is_boundary(cur), "bridged": False,
               "to": None, "to_ts": ""}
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
                           "missing": rep["tail"], "earlier": 0, "boundary": False,
                           "bridged": True, "to": rep["predecessor"], "to_ts": "",
                           "repair": rep})
    path.reverse()
    breaks.reverse()
    return path, breaks


def break_note(brk):
    """The note the rendering puts where a record's parent link could not be followed as
    recorded."""
    if brk["why"] == "preserved-tail":
        rep = brk["repair"]
        note = ("The compaction at boundary %s kept the last %s before it, and its parent links "
                "loop back to it. Its summary comes next, then the kept messages in the order the "
                "compaction listed them, after the last other record written before the boundary"
                % (rep["boundary"][:8], plural(rep["count"], "message")))
        if rep["recorded"]:
            note += "; the first kept message also names that record as its parent"
        return note + "."
    missing = brk["missing"][:8]
    if brk["why"] == "cycle" and brk["boundary"]:
        return ("The compaction at boundary %s names %s as the last message before it, but %s "
                "comes later in the conversation, so the rendering starts at this compaction."
                % (brk["at"][:8], missing, missing))
    if brk["why"] == "cycle":
        return ("The record below names %s as its parent, but %s comes later in the conversation, "
                "so the rendering starts here." % (missing, missing))
    if brk["bridged"]:
        return ("The message below names %s as its parent, but that record was never written, as "
                "happens when a process is killed. The message above it is the newest one written "
                "before it, so the two may not have followed each other." % missing)
    return ("The message below names %s as its parent, but that record was never written, and the "
            "file does not have a message written before this one, so the rendering starts here."
            % missing)


def in_main(rec):
    """Whether a record belongs to a main session's conversation."""
    return not rec.get("isSidechain")


def in_sidechain(rec):
    """Whether a record belongs to a worker's conversation."""
    return bool(rec.get("isSidechain"))


def active_path(objs):
    """The main conversation, first message first, and the places where its recorded links
    could not be followed."""
    return walk_path(objs, in_main)


def sidechain_path(objs):
    """A worker's own records, without the conversation it inherited, as (path, breaks, agent
    id, its last fork-context-ref or None, the number of its fork-context-refs).

    A worker's transcript holds that worker's records, each with `isSidechain` true and the
    worker's `agentId`. The transcript of a fork of the main session starts with a
    `fork-context-ref` record, which does not have a UUID or a parent link, so it is returned
    separately. Other workers, including most forks of workers, do not have a reference; their
    first message is their first record without a parent.
    """
    agents = [o.get("agentId") for o in objs
              if o.get("isSidechain") and o.get("type") in ("user", "assistant")]
    if not agents:
        raise ValueError("the transcript does not contain a worker's user or assistant records")
    path, breaks = walk_path(objs, in_sidechain)
    references = [o for o in objs if o.get("type") == "fork-context-ref"]
    return path, breaks, agents[-1], (references[-1] if references else None), len(references)


def meta_stub(txt, node):
    first = txt.lstrip().splitlines()[0].strip()
    if len(first) > 100:
        first = first[:100] + "…"
    src = node.get("sourceToolUseID")
    via = ", from tool call %s" % src if src else ""
    count = txt.count("\n") + 1
    return ("[[text the harness added, shortened to its first line: %s (%d line%s%s)]]"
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
    them. The <note> element is left out: it is one of a few fixed sentences the harness repeats,
    and the summary already says what happened."""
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
FORK_BOILERPLATE_RE = re.compile(r"\A<fork-boilerplate>(.*?)</fork-boilerplate>\s*", re.S)
DIRECTIVE_PREFIX = "Your directive:"
LOCAL_COMMAND_RE = re.compile(
    r"\A\s*<command-name>(.*?)</command-name>\s*(?:<command-message>.*?</command-message>\s*)?"
    r"(?:<command-args>(.*?)</command-args>\s*)?\Z", re.S)
LOCAL_OUTPUT_RE = re.compile(r"\A\s*<local-command-(stdout|stderr)>(.*?)</local-command-\1>\s*\Z", re.S)
LOCAL_CAVEAT_RE = re.compile(r"\A\s*<local-command-caveat>.*?</local-command-caveat>\s*\Z", re.S)
# The text of a fork record for an earlier fork: a worker forked from another worker copies that
# worker's records, its fork boilerplate among them. The newest boilerplate on the path started this
# transcript's worker, and its fork record keeps the boilerplate (Renderer.own_fork).
EARLIER_FORK = "[[the fork boilerplate that started a worker this one was forked from, left out]]"


def message_text(content):
    """The text of a user-role message's content, a string or a list of blocks, without its
    <system-reminder> blocks."""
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
    return "\n".join(texts)


def fork_boilerplate(text):
    """The harness's fork boilerplate at the start of `text`, without its tags, or None."""
    m = FORK_BOILERPLATE_RE.match(text)
    return m.group(1).strip() if m else None


def unwrap(text):
    """A message's own words and the framing around them, as (words, framing). framing is
    "mid-turn" (the user's or the coordinator's message delivered while the worker ran), "fork"
    (a fork's boilerplate, with the parent's directive after it when the directive came in the
    same message), "command" (a slash command the user ran, as `/name args`, or its output),
    "caveat" (the harness's note before a command's records; the whole text is framing) or None."""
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
        if rest.startswith(DIRECTIVE_PREFIX):
            rest = rest[len(DIRECTIVE_PREFIX):].strip()
        return rest, "fork"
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
    message block. A task notification has `origin.kind == "task-notification"`, or, when the
    producer of a queued one does not give it an origin, only `commandMode: "task-notification"`,
    which Claude Code reads as a task notification too. A peer's message has
    `origin.kind == "peer"` and `isMeta: true` (so shortening every isMeta record would hide it),
    with its words in an `<agent-message>` or `<cross-session-message>` block. A message from a
    fork's coordinator has `origin.kind == "coordinator"` and no block. A teammate's message has
    neither
    `origin` nor `isMeta` and is otherwise identical to typed text, so only its parsed
    `<teammate-message>` blocks identify it. Blocks are not parsed in a compaction summary or in
    text the harness added without a sender (such as a skill's contents), since those quote them.
    Any other user-role text is `meta` when it has `isMeta` (text the harness added) and `sys`
    otherwise, so it is not shown as the user's: interrupt markers, a worker's brief, a message
    whose `origin.kind` is another kind (such as "plugin"), and every typed prompt of a Claude
    Code version that did not record `origin` yet.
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


def numbered(rec, line):
    """`rec` with `i`, the number of the transcript line it comes from, as its first field, or
    `rec` itself when the line is not known, as for a record that a test builds in memory."""
    return rec if line is None else {"i": line, **rec}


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
    """A tool call in one line: its `description` input whole, or else its arguments as
    key=value pairs, cut to DESCR_WIDTH characters."""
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
    boundary of a repaired compaction; or a /pseudocompact summary without a boundary before it,
    a user record with a null parentUuid. pseudocompact.py writes a fork's pseudocompaction that
    way, since a boundary would cut off the conversation the fork inherited."""
    if is_boundary(rec) or is_repair_marker(rec):
        return True
    return (rec.get("type") == "user" and rec.get("parentUuid") is None
            and pseudo_summary(rec) is not None)


def pseudo_text(rec, kinds):
    """A text /pseudocompact wrote whose head record's `pseudocompact` is one of `kinds`, as
    {"line", "head", "body"}, or None. It is a user message whose text starts with MARKER and
    whose second line is a head record."""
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
            and head.get("pseudocompact") in kinds):
        return None
    return {"line": lines[0], "head": head, "body": lines[2:]}


def pseudo_summary(rec):
    """A summary /pseudocompact wrote, which replaced the context, or None."""
    return pseudo_text(rec, ("reingest", "truncate"))


def added_intervals(iv, k_of):
    """The numbers of the intervals that the renderings /pseudocompact --no-cut added inside `iv`
    contain, read from their `holds` lists. Such a rendering is in the context as long as `iv`
    is."""
    found = set()
    for rec in iv["records"]:
        written = pseudo_text(rec, ("added",))
        if written is not None:
            found |= {k_of[s] for s in written["head"].get("holds", []) if s in k_of}
    return found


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
            boundary = {}
            iv["head"], iv["head_pos"] = first, 0
        elif is_repair_marker(first):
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
    """Returns (rendered, contained_in). rendered is the set of the numbers of the intervals to
    render. contained_in maps each interval that is not rendered, but is contained in the
    pseudocompaction that opens a rendered interval or the live interval in the reader's
    context, to the number of the interval that pseudocompaction opens.

    `missing` adds, newest first, each interval that is not covered yet. The intervals that are
    rendered or in the reader's context are covered, and so are the intervals contained in the
    pseudocompaction at the start of a covered interval. A summary's `holds` also lists what it
    copied from earlier summaries, so the newest pseudocompaction of a series contains the
    intervals of all the pseudocompactions before it. The reader's context is the live interval
    when `live_in_context` (a conversation reading itself back), and empty otherwise; the
    intervals that renderings added by /pseudocompact --no-cut in the live interval contain are
    then covered too (added_intervals)."""
    n = len(intervals)
    k_of = {iv["start"]: iv["k"] for iv in intervals}
    for first, last in ranges:
        if last > n:
            raise ValueError("--intervals names interval %d, but the conversation has %d interval%s"
                             % (last, n, "" if n == 1 else "s"))
    rendered = set()
    for first, last in ranges:
        rendered.update(range(first, last + 1))
    if "all" in words:
        rendered.update(range(1, n + 1))
    if "live" in words:
        rendered.add(n)
    in_context = {n} if live_in_context else set()
    added = added_intervals(intervals[n - 1], k_of) if live_in_context else set()
    if "missing" in words:
        covered = rendered | in_context | added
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
    """The newest of the intervals that the output will include, within `last` intervals and
    `budget` tokens: (rendered, contained_in, kept). The output includes the rendered intervals
    and the intervals contained in the pseudocompaction of a rendered interval; an interval
    contained in the pseudocompaction of the live interval in the reader's context is not part of
    the output, so the limits do not count it, and it stays in contained_in. Each interval is
    measured as it renders under the renderer's topics, so narrower topics fit more of them. The
    intervals kept are consecutive: counting stops at the first interval past a limit. An
    interval in `keep` is kept even past a limit."""
    copied = {k for k, c in contained_in.items() if c in rendered}
    included = sorted(set(rendered) | copied, reverse=True)
    k_of = {iv["start"]: iv["k"] for iv in intervals}
    total, kept = 0, set()
    for k in included:
        iv = intervals[k - 1]
        size = (renderer.size(iv) if k in rendered else
                renderer.summary_sizes(intervals[contained_in[k] - 1], k_of).get(iv["start"], 0))
        over = ((last is not None and len(kept) >= last)
                or (budget is not None and (total + size) // BYTES_PER_TOKEN > budget))
        if over and k not in keep:
            break
        kept.add(k)
        total += size
    return ({k for k in rendered if k in kept},
            {k: c for k, c in contained_in.items() if k in kept or k not in copied}, kept)


def interval_marker(iv):
    return {"r": "interval", "k": iv["k"], "start": iv["start"], "opened": iv["opened"],
            "from": iv["from"], "to": iv["to"]}


# ---- rendering ------------------------------------------------------------------------------

# A placeholder among an interval's own records; assemble() replaces it with the records copied
# from the interval's /pseudocompact summary.
SUMMARY_RECORDS = object()


def own_fork_uuid(path):
    """The newest fork boilerplate started the worker whose transcript this is."""
    return next((o.get("uuid") for o in reversed(path)
                 if o.get("type") == "user" and fork_boilerplate(
                     message_text((o.get("message") or {}).get("content")))), None)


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
        self.own_fork = own_fork_uuid(path)

    def response_of(self, o):
        """The records of `o`'s response, in file order: those on the path, and those whose
        parent is on the path or is another record of the response. It returns them the first
        time it is called for a response, and [] after that. A record without a message id is a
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

    def call_entry(self, block, line):
        """One call of a calls record; `line` is the transcript line of its tool_use."""
        entry = numbered({"n": block.get("name", "?")}, line)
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

    def response(self, o):
        """The records that the response of the assistant record `o` renders to, in order: its
        thinking, its text, and a calls record for its tool calls. The calls of one response
        are one calls record under every set of topics, and the calls of two responses are never
        in the same record. A response writes its thinking and text before its calls; text or
        thinking between two calls would end a calls record, under every set of topics."""
        out, calls = [], []

        def end_calls():
            if calls:
                out.append({"r": "calls", "x": list(calls)})
                calls.clear()

        for record in self.response_of(o):
            part = (record.get("message") or {}).get("content")
            blocks = ([{"type": "text", "text": part}] if isinstance(part, str)
                      else part if isinstance(part, list) else [])
            line = record.get(LINE)
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt in ("text", "thinking"):
                    t = (SR.sub("", b.get("text") or "") if bt == "text"
                         else b.get("thinking") or "").strip()
                    if not t:
                        continue
                    end_calls()
                    if bt == "text" and "assistant" in self.topics:
                        out.append(numbered({"r": "asst", "t": t}, line))
                    elif bt == "thinking" and "thinking" in self.topics:
                        out.append(numbered({"r": "think", "t": t}, line))
                elif bt == "tool_use":
                    self.tools[b.get("name", "?")] += 1
                    if any(t in self.topics for t in TOOL_TOPICS):
                        calls.append(self.call_entry(b, line))
        end_calls()
        return out

    def turn(self, o):
        """The records one transcript record renders to, in order."""
        found = turn_of(o)
        if found is None:
            # Records that are not turns: ai-title, file-history-snapshot, mode, and attachments
            # other than queued messages.
            return []
        role, content, origin, is_meta, command_mode = found
        if role == "assistant":
            return self.response(o)
        return [numbered(rec, o.get(LINE))
                for rec in self.user_turn(o, content, origin, is_meta, command_mode)]

    def user_turn(self, o, content, origin, is_meta, command_mode):
        """The records a user-role record renders to, without their line numbers."""
        if "user" not in self.topics:
            return []
        text = message_text(content)
        if not text:
            return []
        body, framing = unwrap(text)
        if framing == "caveat":
            return []
        if framing == "command":
            return [{"r": "sys", "t": body}] if body else []
        if framing == "fork":
            # The fork that started this transcript's worker keeps its boilerplate, which tells
            # the worker what it is; an earlier fork's is left out.
            own = o.get("uuid") == self.own_fork
            out = [{"r": "fork", "own": True, "t": fork_boilerplate(text)} if own
                   else {"r": "fork", "t": EARLIER_FORK}]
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
        out = []
        head = iv["head"]
        for n, o in enumerate(iv["records"]):
            brk = self.break_at.get(o.get("uuid"))
            if brk:
                out.append({"r": "break", "t": break_note(brk)})
            if n == iv["head_pos"] and head is not None:
                written = iv["pseudocompact"]
                if written is not None and written["head"].get("pseudocompact") == "reingest":
                    out.append(SUMMARY_RECORDS)
                elif written is not None:
                    out.append(numbered({"r": "summary", "t": written["line"]}, head.get(LINE)))
                else:
                    out.append(numbered({"r": "summary",
                                         "t": SR.sub("", content_text(head)).strip()},
                                        head.get(LINE)))
            if o is head:
                continue
            out.extend(self.turn(o))
        self.cache[iv["k"]] = out
        return out

    def summary_records(self, iv, rendered_starts, k_of, kept_starts=None):
        """A /pseudocompact summary's records under the current topics, less the parts for
        intervals that are rendered from the transcript in this rendering and, when
        `kept_starts` is given, for intervals outside it."""
        written = iv["pseudocompact"]
        # Only the records of intervals that this conversation has. The records of a start that
        # is not in k_of would come without an interval number, and that interval counts as
        # missing, so they would also be rendered from the transcript.
        wanted = lambda s: (s in k_of and s not in rendered_starts
                            and (kept_starts is None or s in kept_starts))
        holds = sorted(k_of[s] for s in written["head"].get("holds", []) if wanted(s))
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
            # The resume footer addresses the reader of that summary, not a turn in the interval.
            if keep and rec.get("r") not in ("copied", "head", "resume"):
                rec = self.under_topics(rec)
                if rec is not None:
                    out.append(rec)
        # When every interval the summary contains is either rendered from the transcript or
        # left out, only the `copied` record remains, and it is dropped too.
        return out if len(out) > 1 else []

    def under_topics(self, rec):
        """A record copied from a summary, reduced to the current topics, or None when the
        topics leave it out. Such a record has only the parts its original rendering had, so the
        topics can only remove parts. It keeps its `i`: the summary was rendered from this
        transcript, and Claude Code only appends to a transcript, so the line still holds the
        record."""
        kind = rec.get("r")
        if kind in KIND_TOPIC:
            return rec if KIND_TOPIC[kind] in self.topics else None
        if kind != "calls":
            return rec
        if not any(t in self.topics for t in TOOL_TOPICS):
            return None
        calls = []
        for c in rec.get("x") or []:
            entry = numbered({"n": c.get("n", "?")}, c.get("i"))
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
        """The records of the rendered intervals in conversation order, and each interval's
        (first, last) index in that list. With `kept`, the records copied from summaries are
        only those of the intervals in `kept`."""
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
        return records, spans

    def size(self, iv):
        """The interval's own rendering in bytes as JSONL, without the records it copies."""
        return sum(len(jsonl(rec).encode("utf-8")) for rec in
                   [interval_marker(iv)] + [r for r in self.own(iv) if r is not SUMMARY_RECORDS])

    def summary_sizes(self, iv, k_of):
        """For the /pseudocompact summary at the head of `iv`, the size in bytes of its records
        for each interval of the conversation they belong to, keyed by the interval's start
        (None for records before the summary's first interval marker). `k_of` maps each
        interval's start to its number."""
        sizes, start = collections.Counter(), None
        written = iv["pseudocompact"]
        if written is None or written["head"].get("pseudocompact") != "reingest":
            return sizes
        for rec in self.summary_records(iv, set(), k_of):
            if rec.get("r") == "copied":
                continue
            if rec.get("r") == "interval":
                start = rec.get("start")
            sizes[start] += len(jsonl(rec).encode("utf-8"))
        return sizes


def jsonl(rec):
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"


def md(rec):
    """One record as text for --format md, under a banner line."""
    r = rec.get("r")
    if r == "head":
        return ("# Transcript\n# %s\n# Source: %s\n# Topics: %s\n\n"
                % (rec.get("note", ""), rec.get("src", ""), ", ".join(rec.get("topics", []))))
    if r == "interval" and rec.get("resumed"):
        return "== interval %s, continued\n\n" % rec.get("k")
    if r == "interval":
        return ("=" * 70 + "\n== interval %s, opened by %s, %s to %s\n" % (
            rec.get("k"), rec.get("opened"), rec.get("from"), rec.get("to")) + "=" * 70 + "\n\n")
    if r == "copied":
        holds = ", ".join(str(k) for k in rec.get("holds", []))
        return ("~~~ copied from the pseudocompaction of %s%s\n\n"
                % (rec.get("at"), ": intervals " + holds if holds else ""))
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
            lines.append("  %s%s: %s" % ("[%s] " % c["i"] if "i" in c else "", c.get("n"), what))
            if "out" in c:
                lines.append("    -> %s%s" % ("ERROR " if c.get("err") else "", c["out"]))
    elif "t" in rec:
        lines.append(rec["t"])
    return "--- %s%s%s\n%s\n\n" % ("[%s] " % rec["i"] if "i" in rec else "", r,
                                   " queued" if rec.get("queued") else "", "\n".join(lines))


# ---- reports --------------------------------------------------------------------------------

def ktok(nbytes):
    """A byte count as estimated tokens, BYTES_PER_TOKEN bytes to a token: `~42k`, `~3.1k`."""
    tokens = nbytes / BYTES_PER_TOKEN / 1000
    return "~%dk" % round(tokens) if tokens >= 10 else "~%.1fk" % tokens


def pages(sizes, first, last):
    """Lines `first` to `last` of the output cut into pages of at most PAGE_TOKENS, as (first
    line, last line, bytes) for each page; `sizes[n - 1]` is the size of line n in bytes. A line
    larger than a page is a page of its own."""
    limit = PAGE_TOKENS * BYTES_PER_TOKEN
    out, start, total = [], first, 0
    for n in range(first, last + 1):
        if n > start and total + sizes[n - 1] > limit:
            out.append((start, n - 1, total))
            start, total = n, 0
        total += sizes[n - 1]
    out.append((start, last, total))
    return out


def page_lines(paged):
    """The report's PAGES section: for each rendered interval that is larger than a page, the
    line ranges of its pages and their sizes; empty when every rendered interval fits in one."""
    if not paged:
        return []
    rows = ["PAGES of at most %s tok, one Read call with offset and limit each:"
            % ktok(PAGE_TOKENS * BYTES_PER_TOKEN)]
    over = []
    for k, cut in sorted(paged.items()):
        rows.append("  %2d  %s" % (k, ", ".join("%d-%d %s" % (lo, hi, ktok(n)) if hi > lo
                                                else "%d %s" % (lo, ktok(n))
                                                for lo, hi, n in cut)))
        over += [lo for lo, hi, n in cut if n > PAGE_TOKENS * BYTES_PER_TOKEN]
    if over:
        one = len(over) == 1
        rows.append("  Line%s %s %s larger than a page, so the Read tool shows only %s start. "
                    "--format md breaks a record's text at its own line breaks, and a smaller "
                    "--cap shortens tool inputs and results."
                    % ("" if one else "s", ", ".join(map(str, over)), "is" if one else "are",
                       "its" if one else "their"))
    return rows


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


def walk(objs, scope="main"):
    """The conversation of a scope: (path, breaks, belongs, sidechain agent, fork reference,
    number of fork references)."""
    if scope == "main":
        path, breaks = active_path(objs)
        return path, breaks, in_main, None, None, 0
    path, breaks, agent, reference, count = sidechain_path(objs)
    return path, breaks, in_sidechain, agent, reference, count


def coverage_lines(objs, path, breaks, belongs):
    """The report's lines as (gaps, repairs), each empty when there is nothing to report.

    The gaps say where the rendering lacks part of the conversation: a message whose parent was
    never written, a loop in the parent links that leaves earlier messages out, and a compaction
    whose parent links do not lead to the rendered conversation. Without them, the INTERVALS
    table would describe less than the conversation without saying so. A compaction whose links
    do lead to the rendered conversation is on a branch the conversation left, and a loop that
    leaves out nothing only changes where the rendering starts, so neither is a gap. The repairs
    list the compactions whose parent links loop back to them, and where the rendering placed
    their kept messages."""
    on_path = {o.get("uuid") for o in path}
    index = {o["uuid"]: o for o in objs if "uuid" in o and belongs(o)}
    repaired = [s["repair"] for s in breaks if s["why"] == "preserved-tail"]
    repaired_bounds = {r["boundary"] for r in repaired}

    def apart(o):
        reached, _ = follow_links(o.get("uuid"), index)
        return not any(r.get("uuid") in on_path for r in reached)

    unreached = [o for o in objs if belongs(o) and starts_interval(o) and not is_repair_marker(o)
                 and o.get("uuid") not in on_path and o.get("uuid") not in repaired_bounds
                 and apart(o)]
    gaps = []
    for s in breaks:
        missing = s["missing"][:8]
        if s["why"] == "cycle" and s["earlier"]:
            if s["boundary"]:
                line = ("  At %s, the compaction at boundary %s names %s as the last message before "
                        "it, but %s comes later in the conversation, so the rendering starts at "
                        "that compaction" % (localtime(s["ts"]), s["at"][:8], missing, missing))
            else:
                line = ("  At %s, a record names %s as its parent, but %s comes later in the "
                        "conversation, so the rendering starts at that record"
                        % (localtime(s["ts"]), missing, missing))
            gaps.append("%s; %s written before it %s not in the rendering."
                        % (line, plural(s["earlier"], "message"),
                           "is" if s["earlier"] == 1 else "are"))
        elif s["why"] == "missing" and s["bridged"]:
            gaps.append("  At %s, a message names %s as its parent, but that record was never "
                        "written. In its place, the rendering puts the newest message written "
                        "before it, from %s; the two may not have followed each other."
                        % (localtime(s["ts"]), missing, localtime(s["to_ts"])))
        elif s["why"] == "missing":
            gaps.append("  At %s, the rendering starts with a message that names %s as its parent, "
                        "but that record was never written." % (localtime(s["ts"]), missing))
    if unreached:
        one = len(unreached) == 1
        gaps.append("  %s in the file %s not in the rendering, and %s parent links do not lead to "
                    "the rendered conversation:"
                    % (plural(len(unreached), "compaction"), "is" if one else "are",
                       "its" if one else "their"))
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
            line = ("  %s, boundary %s: its summary and %s follow %s, the last other record "
                    "before the boundary" % (localtime(r["ts"]), r["boundary"][:8],
                                             plural(r["count"], "kept message"),
                                             r["predecessor"][:8]))
            if r["recorded"]:
                line += ("; the first kept message also names %s as its parent"
                         % r["predecessor"][:8])
            repairs.append(line)
    return gaps, repairs


def plural(n, noun):
    """`1 message` or `3 messages`."""
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def status_of(k, n, rendered, contained_in, live_in_context, limited=(), added=()):
    if k in rendered:
        return "rendered"
    if k in contained_in:
        return "contained in the pseudocompaction that opened interval %d" % contained_in[k]
    if live_in_context and k == n:
        return "live: already in your context"
    if k in added:
        return "in your context, added by /pseudocompact --no-cut"
    if k in limited:
        return "left out by the limit"
    return "left out"


def interval_table(intervals, renderer, rendered, contained_in, live_in_context, where=None,
                   limited=()):
    """The INTERVALS table, one line per interval; `where` maps a rendered interval to the
    place in the output it occupies, and `limited` names the intervals that --last, --budget or
    another limit left out. With `live_in_context`, the intervals that renderings added by
    /pseudocompact --no-cut in the live interval contain are in the reader's context too."""
    k_of = {iv["start"]: iv["k"] for iv in intervals}
    added = added_intervals(intervals[-1], k_of) if live_in_context and intervals else set()
    n = len(intervals)
    rows = ["  %2s  %-28s  %-11s  %-11s  %9s  %s" % ("k", "opened by", "from", "to", "own size",
                                                    "status")]
    for iv in intervals:
        k = iv["k"]
        status = status_of(k, n, rendered, contained_in, live_in_context, limited, added)
        if where and k in where:
            status += ": " + where[k]
        rows.append("  %2d  %-28s  %-11s  %-11s  %9s  %s"
                    % (k, iv["opened"], localtime(iv["from"]), localtime(iv["to"]),
                       ktok(renderer.size(iv)) + " tok", status))
    return rows


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("jsonl", help="the session's or worker's transcript: a path, or its file name "
                                  "under ~/.claude/projects (a session id or agent-ID, with or "
                                  "without .jsonl)")
    ap.add_argument("out", help="output path")
    ap.add_argument("--scope", choices=("main", "sidechain"), default="main",
                    help="main: a main session's transcript; sidechain: a worker's transcript")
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
    ap.add_argument("--cap", type=int, default=300, metavar="N",
                    help="cut tool inputs and results to N characters; 0 keeps them whole")
    ap.add_argument("--meta", choices=("stub", "drop", "keep"), default="stub",
                    help="text the harness adds as a user message, such as a skill's contents: "
                         "shorten it to its first line (default), drop it, or keep it whole")
    ap.add_argument("--format", choices=("jsonl", "md"), default="jsonl",
                    help="jsonl (default): one record per line; md: the records as plain text, "
                         "each under a banner line")
    a = ap.parse_args()
    try:
        topics = parse_topics(a.topics)
        # The main conversation is read back by itself, and the live interval is in its
        # context; a worker's records are read by a successor, whose context does not include
        # them.
        words, ranges = parse_intervals(a.intervals or ("missing" if a.scope == "main"
                                                        else "missing,live"))
        source = resolve_transcript(a.jsonl)
    except ValueError as error:
        ap.error(str(error))

    objs, skipped = load(source)
    for n in skipped:
        print("note: skipped line %d, which is not valid JSON; a process killed while writing "
              "leaves such a line" % n)
    try:
        path, breaks, belongs, agent, reference, reference_count = walk(objs, a.scope)
    except ValueError as error:
        ap.error(str(error))
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    intervals = split_intervals(path, by_uuid)
    if not intervals:
        ap.error("%s does not contain a user or assistant message of the main conversation; for a "
                 "worker's transcript, add --scope sidechain" % source if a.scope == "main" else
                 "%s does not contain a user or assistant message to render" % source)
    live_in_context = a.scope == "main"
    try:
        rendered, contained_in = select_intervals(intervals, words, ranges, live_in_context)
    except ValueError as error:
        ap.error(str(error))
    renderer = Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    if a.last is not None and a.last < 1:
        ap.error("--last takes a number of intervals from 1 up")
    kept, limited = None, set()
    if a.last is not None or a.budget is not None:
        before = rendered | {k for k, c in contained_in.items() if c in rendered}
        rendered, contained_in, kept = limit_intervals(intervals, renderer, rendered, contained_in,
                                                     a.last, a.budget)
        limited = before - kept
    records, spans = renderer.assemble(intervals, rendered, kept)

    head = {"r": "head", "scope": a.scope, "src": source, "topics": list(topics),
            "intervals": sorted(rendered), "of": len(intervals),
            "note": ("the main conversation" if a.scope == "main" else
                     "the worker's own records, without the conversation it inherited from its "
                     "parent session" if reference else "the worker's own records")}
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
            head["note"] = ("The worker's own records. The worker also inherited its parent "
                            "session's conversation, up to the parent's message of %s; that "
                            "conversation is in the parent's transcript, not in this one. The "
                            "parent's turns after that time were not in the worker's context."
                            % point.get("timestamp"))
    if "tool-calls" in topics or "tool-results" in topics:
        what = "tool " + " and ".join(word for word, topic in (("inputs", "tool-calls"),
                                                               ("results", "tool-results"))
                                      if topic in topics)
        if a.cap <= 0:
            head["tools"] = "%s are whole" % what
        else:
            head["tools"] = ("%s are cut to %d characters. Line i of the transcript in src holds "
                             "the call with its id and whole input, and the tool_result that names "
                             "that id holds the whole result" % (what, a.cap))
    write = jsonl if a.format == "jsonl" else md
    # line_of[n] is the output line that record n starts on (the head record is line 1), and
    # sizes[n - 1] the size of output line n in bytes, its newline included.
    line_of, sizes = [], []
    with open(a.out, "w", encoding="utf-8") as f:
        for rec in [head] + records:
            text = write(rec)
            line_of.append(len(sizes) + 1)
            f.write(text)
            sizes += [len(part.encode("utf-8")) + 1 for part in text.split("\n")[:-1]]
    last_line, nbytes = len(sizes), sum(sizes)

    print("scope=%s  topics=%s  intervals %s of %d  records=%d  ->  %s"
          % (a.scope, ",".join(topics), ",".join(str(k) for k in sorted(rendered)) or "none",
             len(intervals), sum(1 for r in records if r.get("r") in MESSAGE_KINDS), a.out))
    if renderer.tools:
        print("tool calls:", ", ".join("%s=%d" % kv for kv in renderer.tools.most_common()))
    if a.scope == "sidechain":
        print("sidechain agent=%s" % agent)
        if reference:
            print("fork point: message %s of the parent session %s%s"
                  % (reference.get("parentLastUuid") or "?", reference.get("parentSessionId") or "?",
                     ", at %s" % localtime(point.get("timestamp") or "") if point else
                     ", which this script could not find under %s" % PROJECTS_DIR))
            if reference_count > 1:
                print("%d fork-context-ref records name this agent; the rendering uses the last "
                      "one, as Claude Code does when it resumes the agent" % reference_count)
        else:
            print("fork point: none; the transcript does not have a fork-context-ref record")
    gaps, repairs = coverage_lines(objs, path, breaks, belongs)
    for text in gaps + repairs:
        print(text)

    # Each rendered interval's place in the output: its lines, its size in tokens, and its
    # pages when it is larger than one page.
    where, paged = {}, {}
    for k, (first, last) in spans.items():
        lo = line_of[first + 1]
        hi = line_of[last + 2] - 1 if last + 2 < len(line_of) else last_line
        where[k] = "lines %d-%d, %s tok" % (lo, hi, ktok(sum(sizes[lo - 1:hi])))
        cut = pages(sizes, lo, hi)
        if len(cut) > 1:
            where[k] += ", %d pages" % len(cut)
            paged[k] = cut
    print()
    print("INTERVALS (%d in the conversation):" % len(intervals))
    for text in interval_table(intervals, renderer, rendered, contained_in, live_in_context, where,
                               limited):
        print(text)
    print("  output: %d lines, %s tok" % (last_line, ktok(nbytes)))
    rows = page_lines(paged)
    if rows:
        print()
        for text in rows:
            print(text)


if __name__ == "__main__":
    main()
