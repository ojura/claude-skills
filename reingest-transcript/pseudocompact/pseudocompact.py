#!/usr/bin/env python3
"""Pseudocompaction: a transcript's conversation replaced by a rendering of it, or by a notice.

The /pseudocompact command and the --write option make the same summary. Its first line
starts with "[pseudocompact] " and says what it contains; the second is its head record, whose
`holds` lists the start of every interval in it. extract.py recognizes a summary by those two
lines when it renders a later interval, and copies the summary's records instead of rendering
those intervals again.

For a running session, the pseudocompact plugin's /pseudocompact runs this with the session's
id. It prints one JSON line, the report, and after it, when the report says ok and the run is
not a dry run, the summary: the text that goes into the compaction's instructions, which the
pseudocompact-compaction plugin hands the engine as the whole conversation.

With --write, this writes the pseudocompaction into a transcript that is not running: a main
session's, or with --agent a worker's sidechain, which its parent then resumes with SendMessage
under the same agent id. The records appended are the ones the engine reads on a resume:
- a main session gets a compact_boundary whose logicalParentUuid names its newest message, the
  summary as a user message under it, and a last-prompt naming the summary, since a resume
  starts from the message the file's last last-prompt names;
- a worker gets the same boundary and summary, with its isSidechain and agentId;
- a fork gets the summary as a user message with a null parentUuid and a logicalParentUuid
  naming its newest message, and no boundary: on a resume the engine cuts a worker's request at its last
  compact_boundary, which would cut off the parent's prefix that the fork-context-ref puts in
  front. Unless --keep-fork-point, a new fork-context-ref also moves the fork's start to its
  parent's newest message, whose conversation the parent's own requests keep in the prompt
  cache; a resume uses the file's last fork-context-ref.
Nothing earlier in the file changes, so the report's `truncate -s` line undoes the write.

Without --truncate the summary is a rendering of the transcript under --topics. Its intervals
default to `missing,live`: the live interval, which the compaction takes out of the context,
and every interval that no copied pseudocompaction contains. The default keeps the newest
of those intervals that fit in half of the room, measured as they render under the chosen
topics, so the conversation has the other half to go on in; the live interval stays whatever
its size. The room is --budget, which the plugin computes from the session's context; a --write
without --budget takes the largest context the transcript's own records show: an
auto-compaction's preTokens, or else the largest request a response reports. --last N keeps the
newest N instead, and an explicit --intervals list keeps what it names. A rendering larger than
the whole room is refused, and the report names the --last that fits.

Usage:
    python3 pseudocompact.py <session id | SESSION.jsonl> [--truncate] [--topics LIST]
        [--intervals LIST] [--last N] [--cap 300] [--meta stub|drop|keep] [--budget TOKENS]
        [--dry-run]
    python3 pseudocompact.py <session id | SESSION.jsonl | agent-ID.jsonl> --write [--agent ID]
        [--keep-fork-point] [--json] [the options above]
"""
import argparse
import datetime
import glob
import importlib.util
import json
import os
import sys
import time
import uuid as uuidlib

# extract.py is the reingest-transcript skill's, one folder up from this plugin's.
SKILL = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_spec = importlib.util.spec_from_file_location("reingest_extract", os.path.join(SKILL, "extract.py"))
extract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(extract)

SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")
# The share of the room a default rendering may take: the conversation goes on in the rest.
DEFAULT_SHARE = 0.5
# A foreground tool call runs at most ten minutes, so a worker whose last call has no result
# and whose file is older than that is not waiting on it.
TOOL_CALL_LIMIT_S = 600
# The fields a written record copies from the record before it, as the engine's records have them.
CONTEXT_FIELDS = ("userType", "entrypoint", "cwd", "sessionId", "version", "gitBranch", "slug",
                  "teamName", "agentName")
LEGEND = ("Each line after this one is one JSON record, and r says what it is: user (typed by the "
          "user), team (a message from another agent), task (a task notification), meta (text the "
          "harness added, shortened to its first line), sys (other text the harness added), asst "
          "(your text), think (your thinking), calls (tool calls: n the tool, d its description or "
          "its arguments cut to 80 characters, in its input, out its result), summary (a "
          "compaction's summary), interval (where an interval starts), copied (where the records "
          "copied from an earlier pseudocompaction start), break (where a message's recorded "
          "parent link could not be followed).")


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


def emit(report, summary=None):
    sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    if summary is not None:
        sys.stdout.write(summary)


# ---- the target ------------------------------------------------------------------------------

def agent_transcript(session_arg, agent_id):
    """The sidechain transcript of `agent_id` in the session `session_arg` names: under its
    subagents folder, a workflow's included, as agent-<id>.jsonl or agent-<name>-<id>.jsonl."""
    base = extract.resolve_transcript(session_arg)[:-len(".jsonl")]
    found = [p for p in glob.glob(os.path.join(glob.escape(base), "subagents", "**", "agent-*.jsonl"),
                                  recursive=True)
             if os.path.basename(p) in ("agent-%s.jsonl" % agent_id,)
             or os.path.basename(p).endswith("-%s.jsonl" % agent_id)]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ValueError("no transcript of agent %s under %s/subagents" % (agent_id, base))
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
    """The tool_use ids of the newest assistant message in `path` that no tool_result in `path`
    answers."""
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
    """The message of a parent's conversation where a fork's inherited conversation can end: the
    newest user or assistant record, or, while the parent's newest response waits on a tool call
    (as when the parent runs this), the newest one before that response, which is also where the
    conversation its running request sends ends."""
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
    preTokens, which the engine records at its compaction threshold, or else the largest request
    one of its responses reports; None when they show none."""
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
    return ("%s/pseudocompact --truncate cleared the context at %s. The transcript %s keeps the "
            "conversation; /pseudocompact renders it back.%s\n%s"
            % (extract.MARKER, now_local(), source, line_tail, jline(head)))


def plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs, skipped, belongs,
         budget, line_tail="", room_words="the context has room for"):
    """What the summary holds and its text, as (report, summary or None). `line_tail` ends the
    summary's first line (a fork's note on its new prefix); `room_words` says what `budget` is."""
    intervals = extract.split_intervals(path, by_uuid)
    if not intervals:
        return {"ok": False, "message": "The walk found no conversation entry in %s." % source}, None
    n = len(intervals)
    rendered, carried_by = extract.select_intervals(intervals, words, ranges, False)
    renderer = extract.Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    live = {n} & rendered
    selected_all = (set(rendered), dict(carried_by))

    def limit(last=None, cap_tokens=None):
        return extract.limit_intervals(intervals, renderer, selected_all[0], selected_all[1],
                                       last, cap_tokens, keep=live)

    def holds_phrase(selected, held):
        phrase = "%s of %d (%s)" % (counted("interval", selected), n, ", ".join(topics))
        if held:
            sources = len(set(held.values()))
            phrase += (", and %s copied from %s"
                       % (counted("interval", held), "the earlier pseudocompaction" if sources == 1
                          else "%d earlier pseudocompactions" % sources))
        return phrase

    def summary_of(selected, held, kept):
        records, _ = renderer.assemble(intervals, selected, kept)
        holds = [iv["start"] for iv in intervals if iv["k"] in selected or iv["k"] in held]
        head = {"r": "head", "pseudocompact": "reingest", "src": source, "topics": list(topics),
                "holds": holds, "at": stamp(), "legend": LEGEND}
        line = ("%s/pseudocompact replaced the context at %s with the conversation rendered from "
                "the transcript %s: %s.%s" % (extract.MARKER, now_local(), source,
                                              holds_phrase(selected, held), line_tail))
        return line + "\n" + jline(head) + "\n" + "".join(extract.jsonl(r) for r in records)

    before = rendered | set(carried_by)
    kept, why = None, None
    if a.last is not None:
        rendered, carried_by, kept = limit(last=a.last)
        why = "--last %d" % a.last
    elif budget is not None and a.intervals is None:
        share = int(budget * DEFAULT_SHARE)
        rendered, carried_by, kept = limit(cap_tokens=share)
        why = ("the size limit, half of the room (%s tokens), which leaves the conversation the "
               "other half to go on in" % extract.ktok(share * 4))
    limited = before - kept if kept is not None else set()

    summary = summary_of(rendered, carried_by, kept).rstrip("\n")
    nbytes = len(summary.encode("utf-8"))
    tokens = nbytes // 4
    table = extract.interval_table(intervals, renderer, rendered, carried_by, False, limited=limited)
    notes = ["note: line %d of the transcript is not JSON and was skipped" % k for k in skipped]
    # The problems say what the rendering lacks. The repairs, compactions whose kept messages
    # were put back in order, need nothing from the person.
    problems, _ = extract.coverage_lines(objs, path, breaks, belongs)
    notes += problems
    report = {"ok": True, "dry_run": a.dry_run, "tokens": tokens, "budget": budget, "src": source,
              "intervals": [
                  {"k": iv["k"], "opened": iv["opened"], "from": iv["from"], "to": iv["to"],
                   "tokens": renderer.size(iv) // 4,
                   "status": extract.status_of(iv["k"], n, rendered, carried_by, False, limited)}
                  for iv in intervals]}

    if budget is not None and tokens > budget:
        report["ok"] = False
        fit = None
        for last in range(len(rendered | set(carried_by)) - 1, 0, -1):
            selected, held, kept_here = limit(last=last)
            size_bytes = len(summary_of(selected, held, kept_here).encode("utf-8"))
            if size_bytes // 4 <= budget:
                fit = (last, size_bytes)
                break
        advice = ("--last %d fits (%s tokens)." % (fit[0], extract.ktok(fit[1])) if fit else
                  "Not even the live interval alone fits; narrower --topics or a smaller --cap "
                  "would make it smaller.")
        report["message"] = "\n".join(
            ["The rendering of %s comes to %s tokens, and %s %s. %s"
             % (holds_phrase(rendered, carried_by), extract.ktok(nbytes), room_words,
                extract.ktok(budget * 4), advice), "", "INTERVALS:"] + table + notes)
        return report, None

    size = "%s tokens" % extract.ktok(nbytes)
    if budget is not None:
        size += "; %s %s" % (room_words, extract.ktok(budget * 4))
    lines = ["The context %s %s: %s. Transcript: %s"
             % ("would hold" if a.dry_run else "now holds", holds_phrase(rendered, carried_by),
                size, source)]
    if limited:
        lines.append("%s %s left out by %s; --last or --intervals takes more."
                     % (counted("Interval", limited), "is" if len(limited) == 1 else "are", why))
    others = [k for k in range(1, n + 1)
              if k not in rendered and k not in carried_by and k not in limited]
    if others:
        lines.append("%s %s left out." % (counted("Interval", others),
                                          "is" if len(others) == 1 else "are"))
    if a.dry_run:
        lines += ["", "INTERVALS:"] + table
    report["message"] = "\n".join(lines + notes)
    return report, summary


# ---- writing into a transcript ---------------------------------------------------------------

def write(a, topics, words, ranges, target):
    """Writes the pseudocompaction into `target`; returns the report."""
    objs, skipped = extract.load(target)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    sidechain = not any(o.get("type") in ("user", "assistant") and not o.get("isSidechain")
                        for o in objs)
    if sidechain:
        path, breaks, agent, ref, _ = extract.sidechain_path(objs, a.agent)
        belongs = lambda o: o.get("isSidechain") and o.get("agentId") == agent
    else:
        path, breaks = extract.active_path(objs)
        agent, ref, belongs = None, None, (lambda o: not o.get("isSidechain"))
    if not path:
        return {"ok": False, "message": "The walk found no conversation entry in %s." % target}
    leaf = path[-1]
    session_id = leaf.get("sessionId") or ""

    # Only a transcript nobody is writing can take the records: what runs keeps its context in
    # memory and goes on appending to the file.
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
            "Not written: agent %s's last tool call (%s) has no result and its transcript changed "
            "%d seconds ago, so it may still be running. Wait for it to stop, or stop it first."
            % (agent, pending[0], age))}

    # A fork resumes on its parent's conversation; by default up to the parent's newest message.
    retarget, line_tail = None, ""
    if ref is not None and not a.keep_fork_point:
        parent_file = extract.resolve_transcript(ref.get("parentSessionId") or "")
        pobjs, _ = extract.load(parent_file)
        ppath, _ = extract.active_path(pobjs)
        tip = parent_tip(ppath)
        if tip is None:
            return {"ok": False, "message": "Not written: the parent session %s has no record a "
                                            "fork can start from." % ref.get("parentSessionId")}
        retarget = {"type": "fork-context-ref", "agentId": agent,
                    "parentSessionId": ref.get("parentSessionId"), "parentLastUuid": tip["uuid"]}
        point = extract.fork_point(ref)
        line_tail = (" The parent's conversation before this message runs to %s%s."
                     % (extract.localtime(tip.get("timestamp") or ""),
                        ", past where this agent forked (%s)" % extract.localtime(point.get("timestamp") or "")
                        if point else ""))

    budget = a.budget if a.budget is not None else room_of(objs, belongs)
    room_words = ("the context has room for" if a.budget is not None else
                  "the largest context its records show is")
    if a.truncate:
        report, summary = {"ok": True, "dry_run": a.dry_run, "message":
                           "The context %s only a notice." % ("would hold" if a.dry_run else "now holds")}, \
                          truncate_summary(target, line_tail)
    else:
        report, summary = plan(a, topics, words, ranges, target, path, breaks, by_uuid, objs,
                               skipped, belongs, budget, line_tail, room_words)
    if not report["ok"] or a.dry_run:
        return report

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

    problem = check_written(target, sidechain, agent, summary_uuid)
    if problem is not None:
        os.truncate(target, old_size)
        return {"ok": False, "message": "Not written: %s. The file is back at its %d bytes."
                                        % (problem, old_size)}
    report["message"] += "\n" + (
        "Written: %d records at the end of %s; `truncate -s %d %s` undoes it. %s"
        % (len(records), target, old_size, target,
           ("Resume the agent with SendMessage to %s; %s." % (
               agent, "it resumes on its parent's conversation to %s" % extract.localtime(
                   by_uuid_get(retarget, pobjs).get("timestamp") or "") if retarget is not None
               else "it keeps its fork point" if ref is not None else "it starts from the summary"))
           if sidechain else "Resume the session with claude --resume %s." % session_id))
    return report


def by_uuid_get(ref, objs):
    return next((o for o in objs if o.get("uuid") == ref["parentLastUuid"]), {})


def check_written(target, sidechain, agent, summary_uuid):
    """What is wrong with the written file, or None: a resume must start from the summary, and
    extract.py must read the summary as a pseudocompaction."""
    objs, _ = extract.load(target)
    if sidechain:
        # Where the engine's resume starts: the agent's newest record that no other record of it
        # names as its parent, compact_boundary records aside.
        mine = [o for o in objs if o.get("isSidechain") and o.get("agentId") == agent and "uuid" in o]
        parents = {o.get("parentUuid") for o in mine}
        leaves = [o for o in mine if o["uuid"] not in parents and not extract.is_boundary(o)]
        leaf = max(leaves, key=lambda o: o.get("timestamp") or "", default=None)
        path = extract.sidechain_path(objs, agent)[0]
    else:
        prompts = [o for o in objs if o.get("type") == "last-prompt"]
        leaf = {"uuid": prompts[-1].get("leafUuid")} if prompts else None
        path = extract.active_path(objs)[0]
    if leaf is None or leaf.get("uuid") != summary_uuid:
        return "a resume would start from %s, not from the summary" % (leaf or {}).get("uuid")
    intervals = extract.split_intervals(path, {o["uuid"]: o for o in objs if "uuid" in o})
    if not intervals or intervals[-1]["pseudocompact"] is None:
        return "the walk does not read the summary as a pseudocompaction"
    return None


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
              "message": "The context %s only a notice; the transcript keeps the conversation: %s"
                         % ("would hold" if a.dry_run else "now holds", source)},
             None if a.dry_run else truncate_summary(source) + "\n")
        return
    objs, skipped = extract.load(source)
    path, breaks = extract.active_path(objs)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    try:
        report, summary = plan(a, topics, words, ranges, source, path, breaks, by_uuid, objs,
                               skipped, lambda o: not o.get("isSidechain"), a.budget)
    except ValueError as error:
        report, summary = {"ok": False, "message": str(error)}, None
    emit(report, None if a.dry_run or summary is None else summary + "\n")


if __name__ == "__main__":
    main()
