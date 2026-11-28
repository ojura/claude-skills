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
(--answerer), and the room (--budget), the free space (--free) and the auto-compaction threshold
(--limit) when it could measure them. It prints one JSON line, the report. When the report's kind
is "compact", the summary follows it: the text that goes into the compaction's instructions,
which the pseudocompact-compaction plugin hands to Claude Code as the whole conversation. With the
sizes, the report has a `window` field and leaves the rendering's size out of its text: the
plugin puts a line after the report's first line that splits the context window into its parts,
the rendering among them, and after a compaction it counts them again with the rendering in the
context.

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
  fork-context-ref puts in front. A new fork-context-ref can also make the fork's inherited
  conversation run to its parent's newest message, which the parent's own requests keep in the
  prompt cache: --move-fork-point always moves it there, --keep-fork-point never does, and
  --auto-fork-point (the default) moves it while the parent's newest response is younger than
  the cache lifetime its responses wrote, since a fork's own requests do not keep its old end
  cached. A resume uses the file's last fork-context-ref.
The write only appends records, so the report's `truncate -s` line undoes it while nothing has
been appended after them: the line gives the file's size after the write and the summary's
uuid, which then is the file's newest uuid.

A worker's transcript is written only when the worker has stopped. The write is refused while
background work the worker started has not reported back, since its notification resumes the
worker, and while the worker's own newest record is younger than TOOL_CALL_LIMIT_S, unless its
metadata says it finished: it may be waiting on a tool call or on the model's next response.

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
        [--auto-fork-point | --move-fork-point | --keep-fork-point] [--force] [--json]
        [the options above]
    python3 pseudocompact.py <session id> --command=WORDS --answerer=yes|no
        [--budget TOKENS --free TOKENS --limit TOKENS]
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
          "added), fork (where a forked worker started, at the harness's fork boilerplate: own "
          "true marks the one that started you, with the boilerplate in t and your parent's "
          "directive in the team record after it; a fork record without own is an earlier fork, "
          "copied with the records of the worker you were forked from, and every record before "
          "your own fork record is that worker's conversation), asst (assistant text), "
          "think (assistant thinking), calls (the tool calls of one response "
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
          "a turn was running. A call's input and result that the topics left out are still in the "
          "transcript: python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <src> OUT "
          "--topics tool-calls,tool-results --intervals <the call's interval k> --cap 0 renders "
          "them (add --scope sidechain when src is a worker's transcript), and the call is the "
          "one with the same i.")


# The words --meta takes: what to do with the text the harness adds.
META_MODES = ("stub", "drop", "keep")
# The options of the /pseudocompact command, in the order its help lists them: (flag, value,
# what it does, how its value completes). The command's parser, its help and the plugin's
# completion are built from this table. A value completes as one of a set of words
# (("words", words)), as a comma-separated list of them (("list", words)), as the id of one of
# the session's agents (("agents", ())), or not at all (None).
COMMAND_OPTIONS = (
    ("--dry-run", None, "show what the context would hold, and change nothing", None),
    ("--no-cut", None, "add the rendering to the context instead of replacing the context with "
                       "it; by default the rendering holds the intervals the context lacks, as "
                       "many as fit in half of the context's free space", None),
    ("--truncate", None, "replace the context with a short notice instead of a rendering", None),
    ("--agent", "ID", "pseudocompact ID, a subagent of this session that has stopped, instead of "
                      "this conversation; the next SendMessage to it resumes it", ("agents", ())),
    ("--auto-fork-point", None, "with --agent, for a fork (the default): move the end of its "
                                "inherited conversation to the parent's newest message while the "
                                "parent's prompt cache still holds the parent's conversation, and "
                                "leave it where it is otherwise", None),
    ("--move-fork-point", None, "with --agent, for a fork: move the end of its inherited "
                              "conversation to the parent's newest message", None),
    ("--keep-fork-point", None, "with --agent, for a fork: leave the end of its inherited "
                                "conversation where it is", None),
    ("--force", None, "with --agent: write although the agent may still be running, or may be "
                      "resumed by background work it started; the answer lists each finding it "
                      "overrode", None),
    ("--topics", "LIST", "what to render, comma-separated: user, assistant, thinking, tool-calls, "
                         "tool-call-descr, tool-results, or all (default: user,assistant,"
                         "tool-call-descr)", ("list", extract.TOPICS + ("all",))),
    ("--intervals", "LIST", "which intervals to render: live (the one since the last "
                            "compaction), missing (every interval that the rendering does not "
                            "already include through an earlier /pseudocompact summary), all, or "
                            "numbers and ranges such as 2-4 (default: missing,live; with "
                            "--no-cut, missing)", ("list", extract.INTERVAL_WORDS)),
    ("--last", "N", "keep only the newest N intervals", None),
    ("--cap", "N", "with --topics tool-calls or tool-results: cut each string in a tool input, "
                   "and each result, to N characters; 0 keeps them whole (default: 300)", None),
    ("--meta", "MODE", "text the harness adds, such as a skill's contents: stub (shortened to "
                       "its first line, the default), drop, or keep", ("words", META_MODES)),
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
    names = {flag: flag + (" " + value if value else "") for flag, value, _, _ in COMMAND_OPTIONS}
    width = max(len(n) for n in names.values()) + 3
    for flag, _, what, _ in COMMAND_OPTIONS:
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


def stopped_agents(session_arg):
    """The session's agents that have stopped, newest first, for the plugin's --agent
    completion: each one's id (what --agent takes), its name and its description, from its
    metadata. For the completion, an agent has stopped when its metadata says it finished, or
    when its transcript has not changed for TOOL_CALL_LIMIT_S seconds, the longest a tool call
    runs; this reads only the metadata and the file's time. --write applies the full rule in
    write(), which also reads the transcript for background work that has not reported back."""
    base = extract.resolve_transcript(session_arg)[:-len(".jsonl")]
    now, rows = time.time(), []
    for path in glob.glob(os.path.join(glob.escape(base), "subagents", "**", "agent-*.jsonl"),
                          recursive=True):
        try:
            with open(path[:-len(".jsonl")] + ".meta.json", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            meta = {}
        mtime = os.path.getmtime(path)
        if meta.get("finished") is True or now - mtime >= TOOL_CALL_LIMIT_S:
            rows.append({"id": os.path.basename(path)[len("agent-"):-len(".jsonl")],
                         "name": meta.get("name"), "description": meta.get("description") or "",
                         "mtime": mtime})
    return sorted(rows, key=lambda row: -row["mtime"])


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


TASK_NOTICE = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
STARTED_IN_BACKGROUND = re.compile(r"(?:running in background with ID: |agentId: )([\w-]+)")


def record_texts(rec):
    """The text a record carries: a message's string content, its text blocks and tool results,
    and a queued message's prompt."""
    texts = []
    content = (rec.get("message") or {}).get("content")
    blocks = [content] if isinstance(content, str) else content or []
    for block in blocks:
        if isinstance(block, str):
            texts.append(block)
        elif isinstance(block, dict):
            if isinstance(block.get("text"), str):
                texts.append(block["text"])
            inner = block.get("content")
            if isinstance(inner, str):
                texts.append(inner)
            elif isinstance(inner, list):
                texts.extend(b.get("text") for b in inner
                             if isinstance(b, dict) and isinstance(b.get("text"), str))
    prompt = (rec.get("attachment") or {}).get("prompt")
    if isinstance(prompt, str):
        texts.append(prompt)
    return texts


def background_work(objs, belongs):
    """The background work a worker started that has not reported back: each a tool_use id with
    its task id, when its result names one. A call counts as started in the background when its
    input asks for that (run_in_background) or its result says so (a Bash command's "running in
    background with ID", an Agent call's "agentId"), and as ended when a task notification names
    its tool_use id or its task id. Such a notification resumes a worker that has stopped."""
    mine = [o for o in objs if belongs(o)]
    results = {}
    for rec in mine:
        content = (rec.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                results[block.get("tool_use_id")] = block
    started = []
    for rec in mine:
        if rec.get("type") != "assistant":
            continue
        for block in (rec.get("message") or {}).get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            result = results.get(block.get("id"))
            if result is None or result.get("is_error"):
                continue
            said = STARTED_IN_BACKGROUND.search("\n".join(record_texts({"message": {
                "content": [result]}})))
            if said or (block.get("input") or {}).get("run_in_background") is True:
                started.append((block.get("id"), said.group(1) if said else None))
    ended_calls, ended_tasks = set(), set()
    for rec in mine:
        for text in record_texts(rec):
            for notice in TASK_NOTICE.findall(text):
                status = re.search(r"<status>([^<]*)</status>", notice)
                if status and status.group(1).strip() == "running":
                    continue
                ended_calls.update(re.findall(r"<tool-use-id>([^<]+)</tool-use-id>", notice))
                ended_tasks.update(re.findall(r"<task-id>([^<]+)</task-id>", notice))
    return [(call, task) for call, task in started
            if call not in ended_calls and (task is None or task not in ended_tasks)]


def written_by_pseudocompaction(objs):
    """The uuids of the records a pseudocompaction wrote: its summary (which starts with the
    marker) and the compact_boundary above it."""
    by_uuid = {o.get("uuid"): o for o in objs if o.get("uuid")}
    written = set()
    for rec in objs:
        content = (rec.get("message") or {}).get("content")
        if rec.get("type") == "user" and isinstance(content, str) and content.startswith(extract.MARKER):
            written.add(rec["uuid"])
            parent = by_uuid.get(rec.get("parentUuid"))
            if parent is not None and parent.get("subtype") == "compact_boundary":
                written.add(parent["uuid"])
    return written


def last_activity(objs, belongs, target):
    """When the worker last wrote to its transcript, in seconds since the epoch: the newest
    timestamp among its own records, leaving out what a pseudocompaction wrote, or the file's
    modification time when none of them has a timestamp."""
    skip = written_by_pseudocompaction(objs)
    times = []
    for rec in objs:
        stamp_text = rec.get("timestamp")
        if belongs(rec) and isinstance(stamp_text, str) and rec.get("uuid") not in skip:
            try:
                times.append(datetime.datetime.fromisoformat(
                    stamp_text.replace("Z", "+00:00")).timestamp())
            except ValueError:
                continue
    return max(times) if times else os.path.getmtime(target)


def agent_metadata(target):
    """The worker's metadata file beside its transcript, or {}."""
    try:
        with open(target[:-len(".jsonl")] + ".meta.json", encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def parent_cache_warm(pobjs, now=None):
    """Whether the parent's prompt cache still holds its conversation, with the reason in words:
    its newest response is younger than the cache lifetime its responses wrote (an hour when any
    wrote ephemeral_1h, else five minutes). A cache read refreshes that lifetime, so the newest
    response counts whether it wrote or read. A parent whose transcript records no response with
    cache use counts as not holding it."""
    now = time.time() if now is None else now
    newest, hour = None, False
    for rec in pobjs:
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        usage = (rec.get("message") or {}).get("usage") or {}
        creation = usage.get("cache_creation") or {}
        if creation.get("ephemeral_1h_input_tokens"):
            hour = True
        if not (usage.get("cache_read_input_tokens") or usage.get("cache_creation_input_tokens")):
            continue
        try:
            when = datetime.datetime.fromisoformat(
                (rec.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        newest = when if newest is None else max(newest, when)
    if newest is None:
        return False, ("kept: the parent's transcript records no response that used its prompt "
                       "cache, so nothing shows its conversation is still cached")
    lifetime = 3600 if hour else 300
    age = now - newest
    span = "hour" if hour else "five minutes"
    if age < lifetime:
        return True, ("moved to the parent's newest message: the parent's newest response is %s "
                      "old, within the %s its cache entries live, so its conversation is read "
                      "from the cache" % (duration(age), span))
    return False, ("kept: the parent's newest response is %s old, past the %s its cache entries "
                   "live, so both ends are uncached and the fork's own is the shorter"
                   % (duration(age), span))


def duration(seconds):
    """A span of time in words, such as "3 minutes" or "2 hours"."""
    seconds = int(seconds)
    for size, unit in ((3600, "hour"), (60, "minute"), (1, "second")):
        if seconds >= size or size == 1:
            n = seconds // size
            return "%d %s%s" % (n, unit, "" if n == 1 else "s")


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


def context_now(objs, belongs):
    """The tokens the context held at the end of the transcript's newest response: that request's
    input and the response itself; 0 when no response reports its usage."""
    for o in reversed(objs):
        usage = (o.get("message") or {}).get("usage") if o.get("type") == "assistant" else None
        if belongs(o) and isinstance(usage, dict):
            return sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens", "output_tokens"))
    return 0


# ---- the summary -----------------------------------------------------------------------------

def truncate_summary(source, opening="", footer=""):
    """The notice of a --truncate, with the resume framing when written for a subagent."""
    head = {"r": "head", "pseudocompact": "truncate", "src": source, "at": stamp()}
    return ("%s%sAt %s %s context was cleared and replaced with this notice. The transcript %s "
            "keeps the conversation, and a later pseudocompaction without --truncate renders it "
            "back.\n%s%s" % (extract.MARKER, opening, now_local(), "your" if opening else "the",
                             tilde(source), jline(head), footer))


def worker_identity(agent, forked):
    if forked:
        return "You are subagent %s, the final fork in this history." % agent
    return "You are subagent %s. This summary describes your work." % agent


def who_line(identity, ref, retarget_tip=None, point=None, added=False):
    """The start of a worker's summary: which agent reads it, and, for a fork, that the
    conversation in front of the summary is its parent's, which the agent inherited when it was
    forked, and where that conversation ends. `ref` is the fork's last fork-context-ref, or None
    for a worker that is not a fork of a session; `retarget_tip` the parent's record at which the
    new fork-context-ref ends the inherited conversation, and `point` the one at which it ended
    before. With `added` (--no-cut) the summary follows the agent's own records, so only the
    agent is named."""
    if ref is None or added:
        return identity + " "
    when = lambda record: extract.localtime((record or {}).get("timestamp") or "")
    if retarget_tip is not None:
        end = "now runs to %s%s" % (when(retarget_tip), "; before this pseudocompaction it ended at "
                                    "%s" % when(point) if point else "")
    elif point is not None:
        end = "ends at %s, where it ended before" % when(point)
    else:
        end = "ends where it ended before"
    return (identity + " The history above comes from parent session %s and %s. "
            % (ref.get("parentSessionId"), end))


def resume_footer(identity):
    """Put the agent's role next to the incoming message, after the rendering."""
    return "\n" + jline({"r": "resume", "t": (
        identity + " Continue your own conversation from here.")})


# What a worker's summary says when its rendering holds the fork record that started the worker.
OWN_FORK_NOTE = (' Your own conversation begins at the fork record marked "own": true. You inherited '
                 "the earlier records.")


# What a report's first line says the summary goes into, as (after a write, in a dry run).
CONTEXT_HOLDS = ("the context now holds", "the context would hold")
# The same for a rendering that --no-cut adds to the context.
ADDED_HOLDS = ("the context now also holds", "the context would also hold")


def plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs, skipped, belongs,
         budget, opening="", room_note="", holds=CONTEXT_HOLDS, added=False, window=False,
         footer=""):
    """What the summary contains and its text, as (report, summary or None). `opening` starts
    the summary's first line for a worker: which agent it is, and for a fork where its inherited
    conversation ends (who_line); the summary then speaks of "your context", and of the worker's
    own fork record when the rendering holds it (OWN_FORK_NOTE). `room_note` follows the room's
    size in the report and says where the size came from, when it is not the room that
    /pseudocompact computed. `holds` starts the report's first line.

    With `added` (--no-cut) the rendering is added to a context that keeps what it holds, so
    `budget` is the context's free space, the live interval counts as in the context, and so do
    the intervals that the live interval's summary contains. The report then has `nothing` when
    the context lacks no interval.

    With `window` the /pseudocompact plugin puts a line after the report's first line that splits
    the context window into its parts, the rendering among them, so the report does not give the
    rendering's size or the room itself. Its `window` field tells the plugin whether the rendering
    replaces the messages or is added after them."""
    intervals = extract.split_intervals(path, by_uuid)
    if not intervals:
        return {"ok": False, "message": "%s does not contain a user or assistant message to "
                                        "render." % source}, None
    n = len(intervals)
    rendered, contained_in = extract.select_intervals(intervals, words, ranges, added)
    # The intervals that the live interval's summary contains are in the context through it, so
    # an added rendering neither renders nor copies them, unless it renders the live interval.
    in_context = {}
    if added and n not in rendered:
        in_context = {k: v for k, v in contained_in.items() if v == n}
        contained_in = {k: v for k, v in contained_in.items() if v != n}
    # The intervals that earlier --no-cut renderings in the live interval contain are in the
    # context too; select_intervals() covered them.
    added_before = (extract.added_intervals(intervals[-1], {iv["start"]: iv["k"] for iv in intervals})
                    - rendered if added else set())
    if added and not rendered and not contained_in:
        # holds[0] reads "<whose context> now also holds"; its subject names the context.
        return {"ok": True, "nothing": True, "message": (
            "%s already holds every interval of this conversation (%d)."
            % (holds[0].split(" now ")[0], n))}, None
    renderer = extract.Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    live = {n} & rendered
    selected_all = (set(rendered), dict(contained_in))

    def limit(last=None, cap_tokens=None):
        return extract.limit_intervals(intervals, renderer, selected_all[0], selected_all[1],
                                       last, cap_tokens, keep=live)

    def first_line(selected, contained, own_fork=False):
        """The summary's first line: whose context, when, which intervals and how, the topics and
        the transcript; with `own_fork`, where the worker's own conversation starts."""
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
        everything = set(selected) | set(contained)
        whose = "your" if opening else "the"
        tail = OWN_FORK_NOTE if own_fork else ""
        if added:
            return ("%s%sAt %s /pseudocompact --no-cut added %s of %d to %s context%s. Topics: %s. "
                    "Transcript: %s.%s"
                    % (extract.MARKER, opening, now_local(), counted("interval", everything), n,
                       whose, how, ", ".join(topics), tilde(source), tail))
        return ("%s%sAt %s %s context was replaced with %s of %d%s. Topics: %s. Transcript: %s.%s"
                % (extract.MARKER, opening, now_local(), whose, counted("interval", everything),
                   n, how, ", ".join(topics), tilde(source), tail))

    def summary_of(selected, contained, kept):
        records, _ = renderer.assemble(intervals, selected, kept)
        starts = [iv["start"] for iv in intervals if iv["k"] in selected or iv["k"] in contained]
        # An added rendering does not start an interval, so its head says "added", which
        # extract.py does not read as a pseudocompaction that contains intervals.
        head = {"r": "head", "pseudocompact": "added" if added else "reingest", "src": source,
                "topics": list(topics), "holds": starts, "at": stamp(), "legend": LEGEND}
        own_fork = bool(opening) and any(r.get("r") == "fork" and r.get("own") for r in records)
        return (first_line(selected, contained, own_fork) + "\n" + jline(head) + "\n"
                + "".join(extract.jsonl(r) for r in records).rstrip("\n") + footer)

    before = rendered | set(contained_in)
    kept, why = None, None
    if a.last is not None:
        rendered, contained_in, kept = limit(last=a.last)
        why = "by --last %d" % a.last
    elif budget is not None and a.intervals is None:
        share = int(budget * DEFAULT_SHARE)
        rendered, contained_in, kept = limit(cap_tokens=share)
        # Without `window` the report's room or free space line gives the size this refers to.
        size = extract.ktok(budget * extract.BYTES_PER_TOKEN)
        why = ("%s; --last or --intervals can include them"
               % ("to keep half of the %s free tokens for the conversation" % size if added and window
                  else "to keep half of the free space for the conversation" if added
                  else "to keep half of the %s tokens that messages can take before "
                       "auto-compaction free for the conversation" % size if window
                  else "to keep half of the room free for the conversation"))
    limited = before - kept if kept is not None else set()
    if added and before and kept is not None and not kept:
        newest = max(before)
        size = renderer.size(intervals[newest - 1]) // extract.BYTES_PER_TOKEN
        return {"ok": False, "message": (
            "interval %d, the newest one the context lacks, comes to %s tokens, more than half "
            "of the context's free space (%s tokens). --intervals %d adds it when it fits in the "
            "free space." % (newest, extract.ktok(size * extract.BYTES_PER_TOKEN),
                             extract.ktok(budget * extract.BYTES_PER_TOKEN), newest))}, None

    summary = summary_of(rendered, contained_in, kept).rstrip("\n")
    nbytes = len(summary.encode("utf-8"))
    tokens = nbytes // extract.BYTES_PER_TOKEN
    table = extract.interval_table(intervals, renderer, rendered, {**contained_in, **in_context},
                                   added, limited=limited)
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
                   "status": extract.status_of(iv["k"], n, rendered,
                                               {**contained_in, **in_context}, added, limited,
                                               added_before)}
                  for iv in intervals]}

    # What the report says. run_command() puts "Pseudocompacted:", "Dry run, nothing changed:"
    # or "Not pseudocompacted:" in front of its first line, and write() puts "Pseudocompacted:",
    # "Dry run, nothing written:" or "Not written:".
    room_label = "free space" if added else "room"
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
            ["%s of %d come to %s tokens, more than the context has %s for."
             % (counted("interval", rendered | set(contained_in)), n, extract.ktok(nbytes),
                "free space" if added else "room")]
            + field_lines([
                (room_label, room_value),
                ("fits", "%s--last %d, at %s tokens" % (named, fit[0], extract.ktok(fit[1])) if fit
                 else "not even the newest interval alone; narrower --topics, or a smaller --cap "
                      "with tool-calls or tool-results, make the rendering smaller"),
            ]) + [""] + table + ([""] + notes if notes else []))
        return report, None

    others = [k for k in range(1, n + 1)
              if k not in rendered and k not in contained_in and k not in limited
              and k not in in_context and k not in added_before and not (added and k == n)]
    left_out = []
    if limited:
        left_out.append("%s, %s" % (counted("interval", limited), why))
    if others:
        left_out.append("%s, which --intervals does not name" % counted("interval", others))
    held = "%s %s of %d" % (holds[1] if a.dry_run else holds[0],
                            counted("interval", rendered | set(contained_in)), n)
    lines = [held + "." if window else "%s, %s tokens." % (held, extract.ktok(nbytes))]
    if window:
        report["window"] = "adds" if added else "replaces"
    openers = set(contained_in.values())
    lines += field_lines([
        ("topics", ", ".join(topics)),
        ("copied", "%s, from the %s that opened %s"
         % (counted("interval", contained_in),
            "summary of the pseudocompaction" if len(openers) == 1
            else "summaries of the pseudocompactions", counted("interval", openers))
         if contained_in else None),
        (room_label, None if window else room_value),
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

    # The records go into a transcript that is not running: a running session keeps its context
    # in memory, so it would not read them, and it goes on appending to the file. A worker runs
    # on its context in memory and appends to its file, so it must have stopped. Work it started
    # in the background resumes it when it reports back, even after its run finished; and a
    # worker that wrote within TOOL_CALL_LIMIT_S may be waiting on a tool call or on the model's
    # next response, whether or not its newest call has a result. Each of these findings stops
    # the write; --force writes anyway, and the report lists each finding it overrode.
    overridden = []

    def refused(finding, advice):
        if getattr(a, "force", False):
            overridden.append(finding)
            return None
        return {"ok": False, "message": "Not written: %s %s, or give --force to write anyway."
                                        % (finding, advice)}

    if not sidechain:
        pids = running_sessions(session_id)
        if pids:
            refusal = refused("session %s runs in process %s, which keeps its context in memory."
                              % (session_id, ", ".join(map(str, pids))),
                              "Run /pseudocompact in it instead, or end it first")
            if refusal:
                return refusal
    if sidechain:
        background = background_work(objs, extract.in_sidechain)
        if background:
            refusal = refused(
                "agent %s started background work that has not reported back (%s). Its "
                "notification resumes the agent, which then runs on its context in memory and "
                "appends after anything written here, even when its metadata says it finished."
                % (agent, ", ".join("tool call %s" % call + (", task %s" % task if task else "")
                                    for call, task in background)),
                "Wait for the notification, or stop that work first")
            if refusal:
                return refusal
        finished = agent_metadata(target).get("finished") is True
        last = last_activity(objs, extract.in_sidechain, target)
        age = time.time() - last
        pending = unanswered_calls(path)
        if not finished and age < TOOL_CALL_LIMIT_S:
            refusal = refused(
                "agent %s last wrote to its transcript %d seconds ago (%s), within the %d seconds "
                "a tool call or a response can take, and its metadata does not say it finished, "
                "so it may be mid-turn%s. A message on its way to it (SendMessage, a teammate) "
                "also resumes it, and nothing on disk shows one."
                % (agent, age, extract.localtime(datetime.datetime.fromtimestamp(
                    last, datetime.timezone.utc).isoformat()), TOOL_CALL_LIMIT_S,
                   ", waiting on tool call %s" % pending[0] if pending
                   else ", waiting on the model's next response"),
                "Wait until it has stopped, or stop it first")
            if refusal:
                return refusal
    warning_lines = ([""] + ["warning (--force): " + finding for finding in overridden]
                     if overridden else [])

    # A fork resumes on its parent's conversation, up to the end its last fork-context-ref names.
    # --move-fork-point moves that end to the parent's newest message, --keep-fork-point leaves
    # it, and --auto-fork-point (the default) moves it only while the parent's prompt cache
    # holds the parent's conversation: a fork's own requests do not keep its old end in the
    # cache.
    retarget, tip, fork_point_note = None, None, None
    mode = getattr(a, "fork_point", "auto")
    if ref is not None and not a.no_cut and mode != "keep":
        parent_file = extract.resolve_transcript(ref.get("parentSessionId") or "")
        pobjs, _ = extract.load(parent_file)
        if mode == "auto":
            warm, fork_point_note = parent_cache_warm(pobjs)
            mode = "move" if warm else "keep"
        else:
            fork_point_note = "moved to the parent's newest message, as --move-fork-point asks"
    elif ref is not None and not a.no_cut:
        fork_point_note = "kept where it was, as --keep-fork-point asks"
    if ref is not None and not a.no_cut and mode == "move":
        ppath, _ = extract.active_path(pobjs)
        tip = parent_tip(ppath)
        if tip is None:
            return {"ok": False, "message": "Not written: the parent session %s does not have a "
                                            "user or assistant message at which the fork's "
                                            "inherited conversation could end."
                                            % ref.get("parentSessionId")}
        retarget = {"type": "fork-context-ref", "agentId": agent,
                    "parentSessionId": ref.get("parentSessionId"), "parentLastUuid": tip["uuid"]}
    # Repeat the same identity before and after the rendered history. A fork may be created
    # from another worker's records even when it does not inherit a live session prefix.
    opening, footer = "", ""
    if sidechain:
        forked = ref is not None or extract.own_fork_uuid(path) is not None
        identity = worker_identity(agent, forked)
        point = extract.fork_point(ref) if ref is not None else None
        opening = who_line(identity, ref, tip, point, added=a.no_cut)
        footer = resume_footer(identity)

    who = "agent %s" % agent if sidechain else "the session"
    if a.no_cut:
        # The free space: the context's limit less what the context held at the newest response.
        # /pseudocompact passes the limit of its own session, whose model the agent shares unless
        # it was started on another one; without it, the largest context the transcript records.
        limit = a.limit if a.limit is not None else room_of(objs, belongs)
        now = context_now(objs, belongs)
        budget = a.budget if a.budget is not None else (None if limit is None else max(0, limit - now))
        room_note = "" if a.budget is not None else (
            ", %s less the %s tokens the context held at its newest response"
            % ("the session's limit" if a.limit is not None else "the largest context recorded in "
               "the transcript", extract.ktok(now * extract.BYTES_PER_TOKEN)))
        holds = ("%s's context now also holds" % who, "%s's context would also hold" % who)
    else:
        budget = a.budget if a.budget is not None else room_of(objs, belongs)
        room_note = "" if a.budget is not None else ", the largest context recorded in the transcript"
        holds = ("%s resumes with" % who, "%s would resume with" % who)
    if a.truncate:
        report, summary = ({"ok": True, "dry_run": a.dry_run,
                            "message": "%s only a notice." % holds[1 if a.dry_run else 0]},
                           truncate_summary(target, opening, footer))
    else:
        report, summary = plan(a, topics, words, ranges, target, path, breaks, by_uuid, objs,
                               skipped, belongs, budget, opening, room_note, holds,
                               added=a.no_cut, footer=footer)
    if not report["ok"]:
        return {**report, "message": "Not written: " + report["message"]}
    if report.get("nothing"):
        return {**report, "message": "Nothing written: " + report["message"]}
    fork_point_rows = [("fork point", fork_point_note)] if fork_point_note else []
    if overridden:
        report["warnings"] = overridden
    if a.dry_run:
        return {**report, "message": "\n".join(["Dry run, nothing written: " + report["message"]]
                                                + field_lines(fork_point_rows) + warning_lines)}

    fields = {k: leaf[k] for k in CONTEXT_FIELDS if k in leaf}
    if sidechain:
        fields.update(isSidechain=True, agentId=agent)
    summary_uuid = str(uuidlib.uuid4())
    records = []
    if a.no_cut:
        # The rendering follows the newest record, so the agent resumes with its whole context
        # and the rendering after it. isMeta keeps it from showing as a message the user typed.
        records.append({"parentUuid": leaf.get("uuid"), **fields, "type": "user", "isMeta": True,
                        "message": {"role": "user", "content": summary},
                        "uuid": summary_uuid, "timestamp": stamp(1)})
    elif ref is not None:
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

    problem = check_written(target, sidechain, summary_uuid, a.no_cut)
    if problem is not None:
        os.truncate(target, old_size)
        return {"ok": False, "message": "Not written: %s. The appended records were removed; the "
                                        "file is back to its %d bytes." % (problem, old_size)}
    if not sidechain:
        resume = "claude --resume %s" % session_id
    elif a.no_cut:
        resume = "SendMessage to %s; it resumes with its context and the rendering after it" % agent
    elif retarget is not None:
        resume = ("SendMessage to %s; it resumes with its parent's conversation up to %s"
                  % (agent, extract.localtime(by_uuid_get(retarget, pobjs).get("timestamp") or "")))
    else:
        resume = "SendMessage to %s; %s" % (
            agent, "its inherited conversation still ends where it did" if ref is not None
            else "it starts from the summary")
    new_size = os.path.getsize(target)
    first, rest = (report["message"].split("\n", 1) + [""])[:2]
    report["message"] = "\n".join(
        [("Reingested: " if a.no_cut else "Pseudocompacted: ") + first] + ([rest] if rest else [])
        + field_lines([("written", "%d records at the end of %s" % (len(records), tilde(target))),
                       ("undo", "truncate -s %d %s, only while the file is still %d bytes and "
                                "its newest record with a uuid is this write's %s: it also cuts "
                                "whatever was appended after this write"
                        % (old_size, tilde(target), new_size, summary_uuid)),
                       *fork_point_rows,
                       ("resume", resume)]) + warning_lines)
    report["undo"] = {"truncateTo": old_size, "whileSize": new_size, "whileLastUuid": summary_uuid}
    return report


def by_uuid_get(ref, objs):
    return next((o for o in objs if o.get("uuid") == ref["parentLastUuid"]), {})


def check_written(target, sidechain, summary_uuid, added=False):
    """What is wrong with the written file, or None: a resume must start from the summary, and
    extract.py must read the summary as a pseudocompaction. An added rendering (`added`) is not
    a pseudocompaction: the walk must end at it, inside the interval it follows."""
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
    if added:
        if not path or path[-1].get("uuid") != summary_uuid:
            return "the walk of the transcript does not end at the added rendering"
        return None
    intervals = extract.split_intervals(path, {o["uuid"]: o for o in objs if "uuid" in o})
    if not intervals or intervals[-1]["pseudocompact"] is None:
        return "extract.py does not read the summary as a pseudocompaction"
    return None


def options_table():
    """The option table as the plugin's completion reads it: each option's flag, value, what it
    does and how its value completes, and the words that ask for the help."""
    return {"options": [{"flag": flag, "value": value, "what": what,
                         "complete": None if completion is None else
                         {"kind": completion[0], "words": list(completion[1])}}
                        for flag, value, what, completion in COMMAND_OPTIONS],
            "help": list(HELP_WORDS)}


def command_options(words):
    """The /pseudocompact words as the options plan() and write() take, or a Refusal saying what
    is wrong with them."""
    cp = Parser(prog="/pseudocompact", add_help=False, allow_abbrev=False)
    for flag, value, _, _ in COMMAND_OPTIONS:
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
    if c.no_cut and c.truncate:
        raise Refusal("--no-cut adds a rendering to the context, and --truncate replaces the "
                      "context with a notice, so they do not go together")
    c.fork_point = fork_point_mode(c, Refusal)
    if c.force and c.agent is None:
        raise Refusal("--force goes with --agent")
    if c.meta is not None and c.meta not in META_MODES:
        raise Refusal("--meta takes %s or %s, not %s" % (", ".join(META_MODES[:-1]),
                                                         META_MODES[-1], c.meta))
    for flag in ("last", "cap"):
        value = getattr(c, flag)
        if value is not None:
            if not value.isdigit():
                raise Refusal("--%s takes a whole number, not %s" % (flag, value))
            setattr(c, flag, int(value))
    return c


FORK_POINT_FLAGS = (("auto_fork_point", "--auto-fork-point", "auto"),
                    ("move_fork_point", "--move-fork-point", "move"),
                    ("keep_fork_point", "--keep-fork-point", "keep"))


def fork_point_mode(options, error):
    """What a write does with a fork's fork point, from the options: "auto" (the default),
    "move" or "keep". The three flags exclude each other, and each goes with --agent and with a
    cut, since --no-cut leaves a fork's inherited conversation where it is."""
    given = [flag for attr, flag, _ in FORK_POINT_FLAGS if getattr(options, attr, False)]
    if len(given) > 1:
        raise error("%s and %s do not go together" % (given[0], given[1]))
    if given and getattr(options, "agent", None) is None:
        raise error("%s goes with --agent" % given[0])
    if given and getattr(options, "no_cut", False):
        raise error("%s goes with a cut: --no-cut leaves a fork's inherited conversation where "
                    "it is" % given[0])
    return next((mode for attr, _, mode in FORK_POINT_FLAGS if getattr(options, attr, False)),
                "auto")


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


def run_command(session, words, budget, answerer, free=None, limit=None):
    """The /pseudocompact command's answer, as (report, summary or None). `budget` is the room
    the context has for messages after a cut, `free` its free space now and `limit` the tokens
    at which it compacts; the plugin measures all three in its session.

    The report's `kind` says what the plugin does with it. It shows "help", "refused", "nothing",
    "dry-run" and "agent" (the report of a write into a subagent's transcript) as they are.
    "compact" comes with the summary, which the plugin passes as the compaction's instructions,
    and with `message` to show at once and `done` to show in the notice after the compaction.
    "reingest" (--no-cut) comes with the rendering, which the plugin adds to the context as a
    message the model reads, and with `message` to show."""
    if any(w in HELP_WORDS for w in words):
        return {"ok": True, "kind": "help", "message": command_help()}, None
    try:
        c = command_options(words)
        a = argparse.Namespace(
            agent=c.agent, fork_point=c.fork_point, force=c.force, truncate=c.truncate,
            no_cut=c.no_cut, dry_run=c.dry_run, intervals=c.intervals, last=c.last,
            cap=300 if c.cap is None else c.cap, meta=c.meta or "stub", budget=budget,
            limit=limit, write=c.agent is not None, json=True)
        topics = extract.parse_topics(c.topics or ",".join(extract.DEFAULT_TOPICS))
        # A cut takes the live interval out of the context, so by default it is rendered too;
        # with --no-cut the context keeps it.
        words_, ranges = extract.parse_intervals(
            c.intervals or ("missing" if c.no_cut else "missing,live"))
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
    if a.no_cut:
        return reingest(a, topics, words_, ranges, extract.resolve_transcript(session), free)
    if not a.dry_run and not answerer:
        return {"ok": False, "kind": "refused", "message": (
            "Not pseudocompacted: the pseudocompact-compaction plugin, which hands the rendering "
            "to Claude Code, is not loaded. Link it with `ln -s %s "
            "~/.claude/skills/pseudocompact-compaction` and run /reload-plugins."
            % tilde(os.path.join(SKILL, "pseudocompact-compaction")))}, None
    source = extract.resolve_transcript(session)
    # The plugin passes the room when it could measure the session's context; it then adds the
    # line that splits the window to the report (plan()).
    window = budget is not None
    if a.truncate:
        report = {"ok": True, "tokens": 0, "message": "\n".join(
            ["%s only a notice." % CONTEXT_HOLDS[1 if a.dry_run else 0]]
            + field_lines([("transcript", tilde(source))]))}
        if window:
            report["window"] = "replaces"
        summary = None if a.dry_run else truncate_summary(source)
    else:
        objs, skipped = extract.load(source)
        path, breaks = extract.active_path(objs)
        by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
        try:
            report, summary = plan(a, topics, words_, ranges, source, path, breaks, by_uuid, objs,
                                   skipped, extract.in_main, budget, window=window)
        except ValueError as error:
            report, summary = {"ok": False, "message": refusal(error)}, None
    if not report["ok"]:
        return {**report, "kind": "refused", "message": "Not pseudocompacted: " + report["message"]}, None
    if a.dry_run:
        return {**report, "kind": "dry-run", "message": "Dry run, nothing changed: " + report["message"]}, None
    # With `window` the plugin measures the rendering once it is in the context.
    ready = ("The notice is ready." if a.truncate else "The rendering is ready." if window
             else "The rendering is ready (%s tokens)." % extract.ktok(len(summary.encode("utf-8"))))
    return {**report, "kind": "compact",
            "message": ready + " The compaction that replaces the context with it starts as soon "
                               "as this command has answered.",
            "done": "Pseudocompacted: " + report["message"]}, summary


def reingest(a, topics, words, ranges, source, free):
    """The answer to /pseudocompact --no-cut in the running session, as run_command() returns
    it: the rendering of what the context lacks, which the plugin adds to the context."""
    objs, skipped = extract.load(source)
    path, breaks = extract.active_path(objs)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    try:
        report, summary = plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs,
                               skipped, extract.in_main, free, holds=ADDED_HOLDS, added=True,
                               window=free is not None)
    except ValueError as error:
        report, summary = {"ok": False, "message": refusal(error)}, None
    if not report["ok"]:
        return {**report, "kind": "refused", "message": "Not reingested: " + report["message"]}, None
    if report.get("nothing"):
        return {**report, "kind": "nothing", "message": "Nothing added: " + report["message"]}, None
    if a.dry_run:
        return {**report, "kind": "dry-run", "message": "Dry run, nothing changed: " + report["message"]}, None
    return {**report, "kind": "reingest", "message": "Reingested: " + report["message"]}, summary


def main():
    if sys.argv[1:] == ["--options-json"]:
        # The plugin reads the option table once a session, for its completion.
        print(json.dumps(options_table(), ensure_ascii=False))
        return
    if len(sys.argv) == 3 and sys.argv[1] == "--agents-json":
        # The plugin's completion of an --agent value: the session's stopped agents.
        try:
            rows = stopped_agents(sys.argv[2])
        except ValueError:
            rows = []
        print(json.dumps(rows, ensure_ascii=False))
        return
    ap = Parser(prog="pseudocompact", add_help=False)
    ap.add_argument("session")
    ap.add_argument("--agent")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--force", action="store_true")
    for _, flag, _ in FORK_POINT_FLAGS:
        ap.add_argument(flag, action="store_true")
    ap.add_argument("--truncate", action="store_true")
    ap.add_argument("--no-cut", action="store_true")
    ap.add_argument("--topics", default=",".join(extract.DEFAULT_TOPICS))
    ap.add_argument("--intervals")
    ap.add_argument("--last", type=int)
    ap.add_argument("--cap", type=int, default=300)
    ap.add_argument("--meta", choices=META_MODES, default="stub")
    ap.add_argument("--budget", type=int)
    ap.add_argument("--free", type=int)
    ap.add_argument("--limit", type=int)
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
                                          a.answerer == "yes", a.free, a.limit)
        except (Refusal, ValueError) as error:
            report, summary = {"ok": False, "kind": "refused", "message": str(error)}, None
        emit(report, None if summary is None else summary + "\n")
        return
    try:
        a = ap.parse_args()
        topics = extract.parse_topics(a.topics)
        words, ranges = extract.parse_intervals(
            a.intervals or ("missing" if a.no_cut else "missing,live"))
        if a.last is not None and a.last < 1:
            raise ValueError("--last takes a number of intervals from 1 up")
        fork_flags = [flag for attr, flag, _ in FORK_POINT_FLAGS if getattr(a, attr)]
        if (a.agent or fork_flags or a.json or a.no_cut or a.force) and not a.write:
            raise ValueError("--agent, %s, --no-cut, --force and --json go with --write"
                             % ", ".join(flag for _, flag, _ in FORK_POINT_FLAGS))
        if a.no_cut and a.truncate:
            raise ValueError("--no-cut does not go with --truncate")
        a.fork_point = fork_point_mode(a, ValueError)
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
