#!/usr/bin/env python3
"""Pseudocompaction: a transcript's conversation replaced by a rendering of it, or by a notice.

The /pseudocompact command and the --write option make the same summary. Its first line starts
with "[pseudocompact] " and says what it contains; the second is its head record, whose `holds`
lists the uuid at which each interval in the summary starts. extract.py recognizes a summary by
those two lines. When a rendering includes the interval that a summary opens, extract.py copies
the summary's records for the intervals in `holds` instead of rendering them again from the
transcript.

For a running session, the pseudocompact plugin's /pseudocompact runs this with the session's
id, the command's words (--command), whether the pseudocompact-compaction plugin is loaded
(--answerer) and the room (--budget). It prints one JSON line, the report. When the report's kind
is "compact", the summary follows it: the text that goes into the compaction's instructions,
which the pseudocompact-compaction plugin hands to Claude Code as the whole conversation.

With --write, this writes the pseudocompaction into a transcript that is not running: a main
session's, or with --agent a worker's sidechain, which its parent then resumes with SendMessage
under the same agent id. The records appended are the ones Claude Code reads on a resume:
- a main session gets a compact_boundary whose logicalParentUuid names its newest message, the
  summary as a user message under it, and a last-prompt naming the summary, since a resume
  starts from the message the file's last last-prompt names;
- a worker that is not a fork gets the same boundary and summary, with its isSidechain and
  agentId;
- a fork gets the summary as a user message with a null parentUuid and a logicalParentUuid
  naming its newest message, and no boundary: on a resume Claude Code cuts a worker's request
  at its last compact_boundary, which would cut off the parent's conversation that the
  fork-context-ref puts in front. Unless --keep-fork-point is given, a new fork-context-ref also
  makes the fork's inherited conversation run to its parent's newest message, which the
  parent's own requests keep in the prompt cache; a resume uses the file's last
  fork-context-ref.
The write only appends records, so the report's `truncate -s` line undoes it.

Without --write or --command, this prints the report and the summary, and changes nothing.

Without --truncate the summary is a rendering of the transcript under --topics. Its intervals
default to `missing,live`, which comes to every interval: the live interval, which the
compaction takes out of the context; each interval that an earlier pseudocompaction contains,
copied from its summary; and every other interval, rendered from the transcript. The default
keeps the newest of these that fit together in half of the room, measured as they render under
the chosen topics, so the conversation has the other half to go on in; the live interval stays
even when it takes more than half. The room is --budget, which the plugin computes from the
session's context; a --write without --budget takes the largest context the transcript's own
records show: an auto-compaction's preTokens, or else the largest request a response reports.
--last N keeps the newest N instead, and an explicit --intervals list keeps what it names. A
rendering larger than the whole room is refused, and the report names the --last that fits.

Usage:
    python3 pseudocompact.py <session id | SESSION.jsonl> [--truncate] [--topics LIST]
        [--intervals LIST] [--last N] [--cap 300] [--meta stub|drop|keep] [--budget TOKENS]
        [--dry-run]
    python3 pseudocompact.py <session id | SESSION.jsonl | agent-ID.jsonl> --write [--agent ID]
        [--keep-fork-point] [--json] [the options above]
    python3 pseudocompact.py <session id> --command=WORDS --answerer=yes|no [--budget TOKENS]
"""
import argparse
import datetime
import glob
import importlib.util
import json
import os
import re
import sys
import time
import uuid as uuidlib

# extract.py is in the reingest-transcript skill's folder, which contains this plugin's folder.
SKILL = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_spec = importlib.util.spec_from_file_location("reingest_extract", os.path.join(SKILL, "extract.py"))
extract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(extract)

SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")
# The share of the room a default rendering may take: the conversation goes on in the rest.
DEFAULT_SHARE = 0.5
# A foreground tool call runs at most ten minutes, so a worker whose last call does not have a
# result, and whose file has not changed for longer than that, is not waiting on it.
TOOL_CALL_LIMIT_S = 600
# The fields that each written record copies from the conversation's newest record, so that it
# has them as Claude Code's own records do.
CONTEXT_FIELDS = ("userType", "entrypoint", "cwd", "sessionId", "version", "gitBranch", "slug",
                  "teamName", "agentName")
LEGEND = ("Each line after this one is one JSON record, and r says what it is: user (text the user "
          "typed), team (a message from another agent), task (a task notification), meta (text "
          "the harness added, by default shortened to its first line), sys (interrupt markers, "
          "slash commands and their output, a subagent's brief, and other text the harness "
          "added), asst (your text), think (your thinking), calls (the tool calls of one response "
          "in x, each with i, n the tool, d its description or else its arguments cut to 80 "
          "characters, id and in its id and input, out its result, and err true when the result "
          "is an error), "
          "summary (a compaction's summary), interval (where an interval starts, or, with resumed "
          "true, where its own records go on after records copied from an earlier "
          "pseudocompaction), copied (where the records copied from an earlier pseudocompaction "
          "start; holds lists their intervals), break (a note where the rendering could not "
          "follow a message's recorded parent link, or repaired a compaction whose parent links "
          "loop, saying what it did). i is the number of the line of the transcript in src that "
          "holds the record, or in calls the call. queued true marks a message that arrived while "
          "a turn was running.")


# The options of the /pseudocompact command, in the order its help lists them: (flag, value,
# what it does). The command's parser and its help are both built from this table.
COMMAND_OPTIONS = (
    ("--dry-run", None, "show what the context would hold, and change nothing"),
    ("--truncate", None, "replace the context with a short notice instead of a rendering"),
    ("--agent", "ID", "pseudocompact ID, a subagent of this session that has stopped, instead of "
                      "this conversation; the next SendMessage to it resumes it"),
    ("--keep-fork-point", None, "with --agent, for a fork: leave the end of its inherited "
                                "conversation where it is, instead of moving it to the parent's "
                                "newest message"),
    ("--topics", "LIST", "what to render, comma-separated: user, assistant, thinking, tool-calls, "
                         "tool-call-descr, tool-results, or all (default: user,assistant,"
                         "tool-call-descr)"),
    ("--intervals", "LIST", "which intervals to render: live (the one since the last "
                            "compaction), missing (every interval that the rendering does not "
                            "already include through an earlier /pseudocompact summary), all, or "
                            "numbers and ranges such as 2-4 (default: missing,live)"),
    ("--last", "N", "keep only the newest N intervals"),
    ("--cap", "N", "with --topics tool-calls or tool-results: cut each string in a tool input, "
                   "and each result, to N characters; 0 keeps them whole (default: 300)"),
    ("--meta", "MODE", "text the harness adds, such as a skill's contents: stub (shortened to "
                       "its first line, the default), drop, or keep"),
)
HELP_WORDS = ("--help", "-h", "help")
HELP_POINTER = "/pseudocompact --help lists the options."
# The help's text width, which a terminal shows without wrapping.
HELP_WIDTH = 92


def command_help():
    """The /pseudocompact help: what the command does, then each option on its own lines."""
    import textwrap
    intro = [("/pseudocompact replaces this conversation's context with a rendering of its "
              "transcript. By default the rendering has the text of the conversation and a short "
              "description of each tool call, without thinking or tool output. The transcript "
              "keeps everything."),
             ("The conversation is cut into intervals at its compactions. By default the "
              "rendering includes every interval, newest first, as many as fit in half of the "
              "room the context has for messages, and always the live interval, the one since "
              "the last compaction. An interval that an earlier /pseudocompact summary contains "
              "is copied from that summary instead of rendered again.")]
    lines = []
    for paragraph in intro:
        lines += textwrap.wrap(paragraph, HELP_WIDTH, break_on_hyphens=False) + [""]
    lines.append("Options:")
    names = {flag: flag + (" " + value if value else "") for flag, value, _ in COMMAND_OPTIONS}
    width = max(len(n) for n in names.values()) + 3
    for flag, _, what in COMMAND_OPTIONS:
        wrapped = textwrap.wrap(what, HELP_WIDTH - width - 2, break_on_hyphens=False)
        lines.append("  " + names[flag].ljust(width) + wrapped[0])
        lines += [" " * (width + 2) + rest for rest in wrapped[1:]]
    return "\n".join(lines)


class Refusal(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal(message)


def numbers(ks):
    """Interval numbers as ranges: 1-3, 5."""
    parts = []
    for k in sorted(ks):
        if parts and parts[-1][1] == k - 1:
            parts[-1][1] = k
        else:
            parts.append([k, k])
    return ", ".join("%d" % a if a == b else "%d-%d" % (a, b) for a, b in parts)


def counted(word, ks):
    """`intervals 1-3` or `interval 4`."""
    return "%s%s %s" % (word, "" if len(ks) == 1 else "s", numbers(ks))


def now_local():
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def stamp(offset_ms=0):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=offset_ms)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def jline(rec):
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))


def tilde(path):
    """A path under the home folder as ~/..., the way a person reads it."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


# The width of a field's label, so that the fields of one answer line up wherever they come from.
LABEL_WIDTH = len("transcript")


def field_lines(rows):
    """(label, value) pairs as indented lines with the values aligned; empty values left out."""
    return ["  %s  %s" % (label.ljust(LABEL_WIDTH), value) for label, value in rows if value]


def emit(report, summary=None):
    sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    if summary is not None:
        sys.stdout.write(summary)


# ---- the target ------------------------------------------------------------------------------

def agent_transcript(session_arg, agent_id):
    """The transcript of agent `agent_id` in the session that `session_arg` names:
    agent-<id>.jsonl or agent-<name>-<id>.jsonl in the session's subagents folder, or in a
    workflow's folder under it."""
    base = extract.resolve_transcript(session_arg)[:-len(".jsonl")]
    found = [p for p in glob.glob(os.path.join(glob.escape(base), "subagents", "**", "agent-*.jsonl"),
                                  recursive=True)
             if os.path.basename(p) in ("agent-%s.jsonl" % agent_id,)
             or os.path.basename(p).endswith("-%s.jsonl" % agent_id)]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ValueError("%s does not contain a transcript of agent %s"
                         % (tilde(os.path.join(base, "subagents")), agent_id))
    raise ValueError("agent %s has several transcripts: %s" % (agent_id, ", ".join(found)))


def running_sessions(session_id):
    """The pids of running Claude Code processes whose session is `session_id`, from their
    ~/.claude/sessions/<pid>.json records."""
    pids = []
    for p in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(p) as fh:
                rec = json.load(fh)
            if rec.get("sessionId") == session_id:
                os.kill(int(rec["pid"]), 0)
                pids.append(int(rec["pid"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return pids


def unanswered_calls(path):
    """The tool_use ids of the newest assistant message in `path` that do not have a tool_result
    in `path`."""
    answered = {b.get("tool_use_id") for o in path
                for b in ((o.get("message") or {}).get("content") or [])
                if isinstance(b, dict) and b.get("type") == "tool_result"} if path else set()
    newest = next((o for o in reversed(path) if o.get("type") == "assistant"), None)
    if newest is None:
        return []
    mid = (newest.get("message") or {}).get("id")
    group = [o for o in path if o.get("type") == "assistant"
             and (o.get("message") or {}).get("id") == mid] if mid else [newest]
    return [b.get("id") for o in group for b in ((o.get("message") or {}).get("content") or [])
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") not in answered]


def parent_tip(path):
    """The record of a parent's conversation at which a fork's inherited conversation can end:
    the newest user or assistant record, or, while the parent's newest response waits on a tool
    call (as when the parent runs this), the newest one before that response. The parent's
    request that is running sends its conversation up to that record, so that part is in the
    prompt cache."""
    convo = [o for o in path if o.get("type") in ("user", "assistant")]
    if not convo:
        return None
    if not unanswered_calls(path):
        return convo[-1]
    newest = next(o for o in reversed(path) if o.get("type") == "assistant")
    mid = (newest.get("message") or {}).get("id")
    first = next(o for o in path if o.get("type") == "assistant"
                 and (o.get("message") or {}).get("id") == mid)
    before = [o for o in path[:path.index(first)] if o.get("type") in ("user", "assistant")]
    return before[-1] if before else None


def room_of(objs, belongs):
    """The largest context the transcript's own records show, in tokens: an auto-compaction's
    preTokens, which Claude Code records at its compaction threshold, or else the largest request
    one of its responses reports; None when the records do not report a size."""
    pre = [(o.get("compactMetadata") or {}).get("preTokens") or 0 for o in objs
           if belongs(o) and extract.is_boundary(o)
           and (o.get("compactMetadata") or {}).get("trigger") == "auto"]
    if any(pre):
        return max(pre)
    seen = [sum(((o.get("message") or {}).get("usage") or {}).get(k) or 0
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            for o in objs if belongs(o) and o.get("type") == "assistant"]
    return max(seen) if seen and max(seen) > 0 else None


# ---- the summary -----------------------------------------------------------------------------

def truncate_summary(source, line_tail=""):
    head = {"r": "head", "pseudocompact": "truncate", "src": source, "at": stamp()}
    return ("%sAt %s the context was cleared and replaced with this notice. The transcript %s keeps "
            "the conversation, and a later pseudocompaction without --truncate renders it back.%s"
            "\n%s" % (extract.MARKER, now_local(), tilde(source), line_tail, jline(head)))


# What a report's first line says the summary goes into, as (after a write, in a dry run).
CONTEXT_HOLDS = ("the context now holds", "the context would hold")


def plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs, skipped, belongs,
         budget, line_tail="", room_note="", holds=CONTEXT_HOLDS):
    """What the summary contains and its text, as (report, summary or None). `line_tail` ends
    the summary's first line (a fork's note on where its inherited conversation now ends);
    `room_note` follows the room's size in the report and says where the size came from, when it
    is not the room that /pseudocompact computed. `holds` starts the report's first line."""
    intervals = extract.split_intervals(path, by_uuid)
    if not intervals:
        return {"ok": False, "message": "%s does not contain a user or assistant message to "
                                        "render." % source}, None
    n = len(intervals)
    rendered, contained_in = extract.select_intervals(intervals, words, ranges, False)
    renderer = extract.Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    live = {n} & rendered
    selected_all = (set(rendered), dict(contained_in))

    def limit(last=None, cap_tokens=None):
        return extract.limit_intervals(intervals, renderer, selected_all[0], selected_all[1],
                                       last, cap_tokens, keep=live)

    def first_line(selected, contained):
        """The summary's first line: when, which intervals and how, the topics and the transcript."""
        if contained:
            sources = len(set(contained.values()))
            copied = "copied from %s" % ("the earlier pseudocompaction" if sources == 1
                                         else "%d earlier pseudocompactions" % sources)
        if selected and contained:
            how = (": %s rendered from the transcript, and %s %s"
                   % (counted("interval", selected), counted("interval", contained), copied))
        elif contained:
            how = ", " + copied
        else:
            how = ", rendered from the transcript"
        return ("%sAt %s the context was replaced with %s of %d%s. Topics: %s. Transcript: %s.%s"
                % (extract.MARKER, now_local(), counted("interval", set(selected) | set(contained)),
                   n, how, ", ".join(topics), tilde(source), line_tail))

    def summary_of(selected, contained, kept):
        records, _ = renderer.assemble(intervals, selected, kept)
        starts = [iv["start"] for iv in intervals if iv["k"] in selected or iv["k"] in contained]
        head = {"r": "head", "pseudocompact": "reingest", "src": source, "topics": list(topics),
                "holds": starts, "at": stamp(), "legend": LEGEND}
        return (first_line(selected, contained) + "\n" + jline(head) + "\n"
                + "".join(extract.jsonl(r) for r in records))

    before = rendered | set(contained_in)
    kept, why = None, None
    if a.last is not None:
        rendered, contained_in, kept = limit(last=a.last)
        why = "by --last %d" % a.last
    elif budget is not None and a.intervals is None:
        share = int(budget * DEFAULT_SHARE)
        rendered, contained_in, kept = limit(cap_tokens=share)
        why = ("to keep half of the room free for the conversation; --last or --intervals can "
               "include them")
    limited = before - kept if kept is not None else set()

    summary = summary_of(rendered, contained_in, kept).rstrip("\n")
    nbytes = len(summary.encode("utf-8"))
    tokens = nbytes // extract.BYTES_PER_TOKEN
    table = extract.interval_table(intervals, renderer, rendered, contained_in, False,
                                   limited=limited)
    notes = ["note: skipped line %d of the transcript, which is not valid JSON" % k
             for k in skipped]
    # The gaps say what the rendering lacks. The repairs stay out of the answer: the rendering
    # already placed those compactions' kept messages, and the user does not need to act on them.
    gaps, _ = extract.coverage_lines(objs, path, breaks, belongs)
    notes += gaps
    report = {"ok": True, "dry_run": a.dry_run, "tokens": tokens, "budget": budget, "src": source,
              "intervals": [
                  {"k": iv["k"], "opened": iv["opened"], "from": iv["from"], "to": iv["to"],
                   "tokens": renderer.size(iv) // extract.BYTES_PER_TOKEN,
                   "status": extract.status_of(iv["k"], n, rendered, contained_in, False, limited)}
                  for iv in intervals]}

    # What the report says. run_command() puts "Pseudocompacted:", "Dry run, nothing changed:"
    # or "Not pseudocompacted:" in front of its first line, and write() puts "Pseudocompacted:",
    # "Dry run, nothing written:" or "Not written:".
    room_value = (None if budget is None else
                  "%s tokens%s" % (extract.ktok(budget * extract.BYTES_PER_TOKEN), room_note))
    if budget is not None and tokens > budget:
        report["ok"] = False
        fit = None
        for last in range(len(rendered | set(contained_in)) - 1, 0, -1):
            selected, contained, kept_here = limit(last=last)
            size_bytes = len(summary_of(selected, contained, kept_here).encode("utf-8"))
            if size_bytes // extract.BYTES_PER_TOKEN <= budget:
                fit = (last, size_bytes)
                break
        named = "--intervals %s " % a.intervals if a.intervals else ""
        report["message"] = "\n".join(
            ["%s of %d come to %s tokens, more than the context has room for."
             % (counted("interval", rendered | set(contained_in)), n, extract.ktok(nbytes))]
            + field_lines([
                ("room", room_value),
                ("fits", "%s--last %d, at %s tokens" % (named, fit[0], extract.ktok(fit[1])) if fit
                 else "not even the newest interval alone; narrower --topics, or a smaller --cap "
                      "with tool-calls or tool-results, make the rendering smaller"),
            ]) + [""] + table + ([""] + notes if notes else []))
        return report, None

    others = [k for k in range(1, n + 1)
              if k not in rendered and k not in contained_in and k not in limited]
    left_out = []
    if limited:
        left_out.append("%s, %s" % (counted("interval", limited), why))
    if others:
        left_out.append("%s, which --intervals does not name" % counted("interval", others))
    lines = ["%s %s of %d, %s tokens."
             % (holds[1] if a.dry_run else holds[0],
                counted("interval", rendered | set(contained_in)), n, extract.ktok(nbytes))]
    openers = set(contained_in.values())
    lines += field_lines([
        ("topics", ", ".join(topics)),
        ("copied", "%s, from the %s that opened %s"
         % (counted("interval", contained_in),
            "summary of the pseudocompaction" if len(openers) == 1
            else "summaries of the pseudocompactions", counted("interval", openers))
         if contained_in else None),
        ("room", room_value),
        ("left out", "; ".join(left_out)),
        ("transcript", tilde(source)),
    ])
    if notes:
        lines += [""] + notes
    if a.dry_run:
        lines += [""] + table
    report["message"] = "\n".join(lines)
    return report, summary


# ---- writing into a transcript ---------------------------------------------------------------

def write(a, topics, words, ranges, target):
    """Writes the pseudocompaction into `target`; returns the report."""
    objs, skipped = extract.load(target)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    sidechain = not any(o.get("type") in ("user", "assistant") and not o.get("isSidechain")
                        for o in objs)
    if sidechain:
        path, breaks, agent, ref, _ = extract.sidechain_path(objs)
        belongs = extract.in_sidechain
    else:
        path, breaks = extract.active_path(objs)
        agent, ref, belongs = None, None, extract.in_main
    if not path:
        return {"ok": False, "message": "%s does not contain a user or assistant message to "
                                        "render." % target}
    leaf = path[-1]
    session_id = leaf.get("sessionId") or ""

    # The records go only into a transcript that is not running: a running session keeps its
    # context in memory, so it would not read them, and it goes on appending to the file.
    if not sidechain:
        pids = running_sessions(session_id)
        if pids:
            return {"ok": False, "message": (
                "Not written: session %s runs in process %s, which keeps its context in memory. "
                "Run /pseudocompact in it instead, or end it first."
                % (session_id, ", ".join(map(str, pids))))}
    pending = unanswered_calls(path)
    age = time.time() - os.path.getmtime(target)
    if sidechain and pending and age < TOOL_CALL_LIMIT_S:
        return {"ok": False, "message": (
            "Not written: agent %s's last tool call (%s) does not have a result yet, and its "
            "transcript changed %d seconds ago, so it may still be running. Wait for it to stop, "
            "or stop it first."
            % (agent, pending[0], age))}

    # A fork resumes on its parent's conversation; by default up to the parent's newest message.
    retarget, line_tail = None, ""
    if ref is not None and not a.keep_fork_point:
        parent_file = extract.resolve_transcript(ref.get("parentSessionId") or "")
        pobjs, _ = extract.load(parent_file)
        ppath, _ = extract.active_path(pobjs)
        tip = parent_tip(ppath)
        if tip is None:
            return {"ok": False, "message": "Not written: the parent session %s does not have a "
                                            "user or assistant message at which the fork's "
                                            "inherited conversation could end."
                                            % ref.get("parentSessionId")}
        retarget = {"type": "fork-context-ref", "agentId": agent,
                    "parentSessionId": ref.get("parentSessionId"), "parentLastUuid": tip["uuid"]}
        point = extract.fork_point(ref)
        line_tail = (" The conversation this agent inherited from its parent now runs to %s%s."
                     % (extract.localtime(tip.get("timestamp") or ""),
                        "; before this pseudocompaction it ended at %s"
                        % extract.localtime(point.get("timestamp") or "") if point else ""))

    budget = a.budget if a.budget is not None else room_of(objs, belongs)
    room_note = "" if a.budget is not None else ", the largest context recorded in the transcript"
    who = "agent %s" % agent if sidechain else "the session"
    holds = ("%s resumes with" % who, "%s would resume with" % who)
    if a.truncate:
        report, summary = ({"ok": True, "dry_run": a.dry_run,
                            "message": "%s only a notice." % holds[1 if a.dry_run else 0]},
                           truncate_summary(target, line_tail))
    else:
        report, summary = plan(a, topics, words, ranges, target, path, breaks, by_uuid, objs,
                               skipped, belongs, budget, line_tail, room_note, holds)
    if not report["ok"]:
        return {**report, "message": "Not written: " + report["message"]}
    if a.dry_run:
        return {**report, "message": "Dry run, nothing written: " + report["message"]}

    fields = {k: leaf[k] for k in CONTEXT_FIELDS if k in leaf}
    if sidechain:
        fields.update(isSidechain=True, agentId=agent)
    summary_uuid = str(uuidlib.uuid4())
    records = []
    if ref is not None:
        if retarget is not None:
            records.append(retarget)
        records.append({"parentUuid": None, "logicalParentUuid": leaf.get("uuid"), **fields,
                        "type": "user", "message": {"role": "user", "content": summary},
                        "uuid": summary_uuid, "timestamp": stamp(1)})
    else:
        boundary_uuid = str(uuidlib.uuid4())
        records.append({"parentUuid": None, "logicalParentUuid": leaf.get("uuid"), **fields,
                        "type": "system", "subtype": "compact_boundary",
                        "content": "Conversation compacted", "isMeta": False, "timestamp": stamp(),
                        "uuid": boundary_uuid, "level": "info",
                        "compactMetadata": {"trigger": "manual"}})
        records.append({"parentUuid": boundary_uuid, **fields, "type": "user",
                        "message": {"role": "user", "content": summary},
                        "uuid": summary_uuid, "timestamp": stamp(1)})
    if not sidechain:
        prompts = [o for o in objs if o.get("type") == "last-prompt" and o.get("lastPrompt")]
        records.append({"type": "last-prompt",
                        "lastPrompt": prompts[-1]["lastPrompt"] if prompts else summary.split("\n", 1)[0],
                        "leafUuid": summary_uuid, "sessionId": session_id})

    old_size = os.path.getsize(target)
    with open(target, "rb") as fh:
        fh.seek(max(0, old_size - 1))
        ends_line = old_size == 0 or fh.read(1) == b"\n"
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(("" if ends_line else "\n") + "".join(jline(r) + "\n" for r in records))

    problem = check_written(target, sidechain, summary_uuid)
    if problem is not None:
        os.truncate(target, old_size)
        return {"ok": False, "message": "Not written: %s. The appended records were removed; the "
                                        "file is back to its %d bytes." % (problem, old_size)}
    if not sidechain:
        resume = "claude --resume %s" % session_id
    elif retarget is not None:
        resume = ("SendMessage to %s; it resumes with its parent's conversation up to %s"
                  % (agent, extract.localtime(by_uuid_get(retarget, pobjs).get("timestamp") or "")))
    else:
        resume = "SendMessage to %s; %s" % (
            agent, "its inherited conversation still ends where it did" if ref is not None
            else "it starts from the summary")
    first, rest = (report["message"].split("\n", 1) + [""])[:2]
    report["message"] = "\n".join(
        ["Pseudocompacted: " + first] + ([rest] if rest else [])
        + field_lines([("written", "%d records at the end of %s" % (len(records), tilde(target))),
                       ("undo", "truncate -s %d %s" % (old_size, tilde(target))),
                       ("resume", resume)]))
    return report


def by_uuid_get(ref, objs):
    return next((o for o in objs if o.get("uuid") == ref["parentLastUuid"]), {})


def check_written(target, sidechain, summary_uuid):
    """What is wrong with the written file, or None: a resume must start from the summary, and
    extract.py must read the summary as a pseudocompaction."""
    objs, _ = extract.load(target)
    if sidechain:
        # Where Claude Code's resume starts: the agent's newest record that is not the parent of
        # another of its records, compact_boundary records aside.
        mine = [o for o in objs if extract.in_sidechain(o) and "uuid" in o]
        parents = {o.get("parentUuid") for o in mine}
        leaves = [o for o in mine if o["uuid"] not in parents and not extract.is_boundary(o)]
        leaf = max(leaves, key=lambda o: o.get("timestamp") or "", default=None)
        path = extract.sidechain_path(objs)[0]
    else:
        prompts = [o for o in objs if o.get("type") == "last-prompt"]
        leaf = {"uuid": prompts[-1].get("leafUuid")} if prompts else None
        path = extract.active_path(objs)[0]
    if leaf is None or leaf.get("uuid") != summary_uuid:
        return "a resume would start from %s, not from the summary" % (leaf or {}).get("uuid")
    intervals = extract.split_intervals(path, {o["uuid"]: o for o in objs if "uuid" in o})
    if not intervals or intervals[-1]["pseudocompact"] is None:
        return "extract.py does not read the summary as a pseudocompaction"
    return None


def command_options(words):
    """The /pseudocompact words as the options plan() and write() take, or a Refusal saying what
    is wrong with them."""
    cp = Parser(prog="/pseudocompact", add_help=False, allow_abbrev=False)
    for flag, value, _ in COMMAND_OPTIONS:
        if value is None:
            cp.add_argument(flag, action="store_true")
        else:
            cp.add_argument(flag)
    try:
        c, unknown = cp.parse_known_args(words)
    except Refusal as error:
        raise Refusal(parser_error(str(error)))
    if unknown:
        raise Refusal("%s is not an option of /pseudocompact" % unknown[0])
    if c.truncate and any(getattr(c, f) is not None for f in ("topics", "intervals", "last", "cap", "meta")):
        raise Refusal("--truncate writes only a notice, so it does not take --topics, --intervals, "
                      "--last, --cap or --meta")
    if c.keep_fork_point and c.agent is None:
        raise Refusal("--keep-fork-point goes with --agent")
    if c.meta is not None and c.meta not in ("stub", "drop", "keep"):
        raise Refusal("--meta takes stub, drop or keep, not %s" % c.meta)
    for flag in ("last", "cap"):
        value = getattr(c, flag)
        if value is not None:
            if not value.isdigit():
                raise Refusal("--%s takes a whole number, not %s" % (flag, value))
            setattr(c, flag, int(value))
    return c


def parser_error(message):
    """argparse's message about a /pseudocompact word, in the words of the other refusals."""
    m = re.match(r"argument (\S+): expected one argument", message)
    if m:
        return "%s needs a value" % m.group(1)
    m = re.match(r"argument (\S+): ignored explicit argument", message)
    if m:
        return "%s does not take a value" % m.group(1)
    return message.replace("argument ", "", 1)


def refusal(error):
    """A refused /pseudocompact word's message: the error as a sentence, and the help pointer."""
    text = str(error).rstrip(".")
    return "%s%s. %s" % (text[:1].upper(), text[1:], HELP_POINTER)


def run_command(session, words, budget, answerer):
    """The /pseudocompact command's answer, as (report, summary or None). The report's `kind`
    says what the plugin does with it. It shows "help", "refused", "dry-run" and "agent" (the
    report of a write into a subagent's transcript) as they are. "compact" comes with the
    summary, which the plugin passes as the compaction's instructions, and with `message` to show
    at once and `done` to show in the notice after the compaction."""
    if any(w in HELP_WORDS for w in words):
        return {"ok": True, "kind": "help", "message": command_help()}, None
    try:
        c = command_options(words)
        a = argparse.Namespace(
            agent=c.agent, keep_fork_point=c.keep_fork_point, truncate=c.truncate,
            dry_run=c.dry_run, intervals=c.intervals, last=c.last,
            cap=300 if c.cap is None else c.cap, meta=c.meta or "stub", budget=budget,
            write=c.agent is not None, json=True)
        topics = extract.parse_topics(c.topics or ",".join(extract.DEFAULT_TOPICS))
        words_, ranges = extract.parse_intervals(c.intervals or "missing,live")
        if a.last is not None and a.last < 1:
            raise ValueError("--last takes a number of intervals from 1 up")
    except (Refusal, ValueError) as error:
        return {"ok": False, "kind": "refused", "message": refusal(error)}, None

    if a.agent is not None:
        a.budget = None
        try:
            report = write(a, topics, words_, ranges, agent_transcript(session, a.agent))
        except ValueError as error:
            report = {"ok": False, "message": "Not written: %s." % str(error).rstrip(".")}
        return {**report, "kind": "dry-run" if a.dry_run and report["ok"] else "agent"}, None
    if not a.dry_run and not answerer:
        return {"ok": False, "kind": "refused", "message": (
            "Not pseudocompacted: the pseudocompact-compaction plugin, which hands the rendering "
            "to Claude Code, is not loaded. Link it with `ln -s %s "
            "~/.claude/skills/pseudocompact-compaction` and run /reload-plugins."
            % tilde(os.path.join(SKILL, "pseudocompact-compaction")))}, None
    source = extract.resolve_transcript(session)
    if a.truncate:
        report = {"ok": True, "tokens": 0, "message": "\n".join(
            ["%s only a notice." % CONTEXT_HOLDS[1 if a.dry_run else 0]]
            + field_lines([("transcript", tilde(source))]))}
        summary = None if a.dry_run else truncate_summary(source)
    else:
        objs, skipped = extract.load(source)
        path, breaks = extract.active_path(objs)
        by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
        try:
            report, summary = plan(a, topics, words_, ranges, source, path, breaks, by_uuid, objs,
                                   skipped, extract.in_main, budget)
        except ValueError as error:
            report, summary = {"ok": False, "message": refusal(error)}, None
    if not report["ok"]:
        return {**report, "kind": "refused", "message": "Not pseudocompacted: " + report["message"]}, None
    if a.dry_run:
        return {**report, "kind": "dry-run", "message": "Dry run, nothing changed: " + report["message"]}, None
    ready = ("The notice is ready." if a.truncate else "The rendering is ready (%s tokens)."
             % extract.ktok(len(summary.encode("utf-8"))))
    return {**report, "kind": "compact",
            "message": ready + " The compaction that replaces the context with it starts as soon "
                               "as this command has answered.",
            "done": "Pseudocompacted: " + report["message"]}, summary


def main():
    ap = Parser(prog="pseudocompact", add_help=False)
    ap.add_argument("session")
    ap.add_argument("--agent")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--keep-fork-point", action="store_true")
    ap.add_argument("--truncate", action="store_true")
    ap.add_argument("--topics", default=",".join(extract.DEFAULT_TOPICS))
    ap.add_argument("--intervals")
    ap.add_argument("--last", type=int)
    ap.add_argument("--cap", type=int, default=300)
    ap.add_argument("--meta", choices=("stub", "drop", "keep"), default="stub")
    ap.add_argument("--budget", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--command")
    ap.add_argument("--answerer", choices=("yes", "no"))
    if any(arg.startswith("--command") for arg in sys.argv[1:]):
        # The /pseudocompact command passes the session, the room, whether the companion plugin
        # is loaded, and the user's words; run_command() parses the words and builds the whole
        # answer.
        try:
            a = ap.parse_args()
            report, summary = run_command(a.session, (a.command or "").split(), a.budget,
                                          a.answerer == "yes")
        except (Refusal, ValueError) as error:
            report, summary = {"ok": False, "kind": "refused", "message": str(error)}, None
        emit(report, None if summary is None else summary + "\n")
        return
    try:
        a = ap.parse_args()
        topics = extract.parse_topics(a.topics)
        words, ranges = extract.parse_intervals(a.intervals or "missing,live")
        if a.last is not None and a.last < 1:
            raise ValueError("--last takes a number of intervals from 1 up")
        if (a.agent or a.keep_fork_point or a.json) and not a.write:
            raise ValueError("--agent, --keep-fork-point and --json go with --write")
        if a.write:
            target = (agent_transcript(a.session, a.agent) if a.agent
                      else extract.resolve_transcript(a.session))
        else:
            source = extract.resolve_transcript(a.session)
    except (Refusal, ValueError) as error:
        if "a" in locals() and getattr(a, "write", False) and not a.json:
            sys.exit("pseudocompact: %s" % error)
        emit({"ok": False, "message": str(error)})
        return

    if a.write:
        try:
            report = write(a, topics, words, ranges, target)
        except ValueError as error:
            report = {"ok": False, "message": str(error)}
        if a.json:
            emit(report)
        else:
            print(report["message"])
        sys.exit(0 if report["ok"] else 1)

    if a.truncate:
        emit({"ok": True, "dry_run": a.dry_run,
              "message": "The summary %s only a notice; the transcript keeps the conversation: %s"
                         % ("would be" if a.dry_run else "is", tilde(source))},
             None if a.dry_run else truncate_summary(source) + "\n")
        return
    objs, skipped = extract.load(source)
    path, breaks = extract.active_path(objs)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    try:
        report, summary = plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs,
                               skipped, extract.in_main, a.budget,
                               holds=("the summary holds", "the summary would hold"))
    except ValueError as error:
        report, summary = {"ok": False, "message": str(error)}, None
    emit(report, None if a.dry_run or summary is None else summary + "\n")


if __name__ == "__main__":
    main()
