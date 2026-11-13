#!/usr/bin/env python3
"""What /pseudocompact puts in the context in place of the conversation.

The pseudocompact plugin's /pseudocompact command runs this with the session's id. It prints one JSON line,
the report, and after it, when the report says ok and the run is not a dry run, the summary:
the text the compaction's instructions carry and the pseudocompact-compaction plugin hands the
engine as the whole conversation. The
engine writes a compact_boundary whose logicalParentUuid names the last message before it, so
the transcript keeps the full history walkable behind the summary.

The summary's first line starts with "[pseudocompact] " and says what it holds; the second is
its head record, whose `holds` lists the start of every interval in it. extract.py recognizes a
summary by those two lines when it renders a later interval, and carries the summary's records
along instead of rendering those intervals again.

Without --truncate the summary is a rendering of the transcript under --topics. Its intervals
default to `missing,live`: the live interval, which the compaction takes out of the context,
and every interval that no carried pseudocompaction summary holds. With --budget, the room the
context has in tokens, the default keeps the newest of those intervals that fit in half of it,
measured as they render under the chosen topics, so the conversation has the other half to go
on in; the live interval stays whatever its size. --last N keeps the newest N instead, and an
explicit --intervals list keeps what it names. A rendering larger than the whole budget is
refused, and the report names the --last that fits.

Usage:
    python3 pseudocompact.py <session id | SESSION.jsonl> [--truncate] [--topics LIST]
        [--intervals LIST] [--last N] [--cap 300] [--meta stub|drop|keep] [--budget TOKENS]
        [--dry-run]
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys

# extract.py is the reingest-transcript skill's, one folder up from this plugin's.
SKILL = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_spec = importlib.util.spec_from_file_location("reingest_extract", os.path.join(SKILL, "extract.py"))
extract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(extract)

# The share of the room a default rendering may take: the conversation goes on in the rest.
DEFAULT_SHARE = 0.5
LEGEND = ("Each line after this one is one JSON record, and r says what it is: user (typed by the "
          "user), team (a message from another agent), task (a task notification), meta (a "
          "harness injection, stubbed), sys (other harness text), asst (your text), think (your "
          "thinking), calls (tool calls: n the tool, d its description or its arguments cut to "
          "80 characters, in its input, out its result), summary (a compaction's summary), "
          "interval (where an interval starts), carried (records an earlier pseudocompaction "
          "rendered), break (where the walk left the recorded chain).")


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


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def emit(report, summary=None):
    sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    if summary is not None:
        sys.stdout.write(summary)


def main():
    ap = Parser(prog="/pseudocompact", add_help=False)
    ap.add_argument("session")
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
        source = extract.resolve_transcript(a.session)
    except (Refusal, ValueError) as error:
        emit({"ok": False, "message": str(error)})
        return

    if a.truncate:
        head = {"r": "head", "pseudocompact": "truncate", "src": source, "at": now_utc()}
        summary = ("%s/pseudocompact --truncate cleared the context at %s. The transcript %s "
                   "keeps the conversation; /pseudocompact renders it back.\n%s\n"
                   % (extract.MARKER, now_local(), source, json.dumps(head, ensure_ascii=False, separators=(",", ":"))))
        emit({"ok": True, "dry_run": a.dry_run,
              "message": "The context %s only a notice; the transcript keeps the conversation: %s"
                         % ("would hold" if a.dry_run else "now holds", source)},
             None if a.dry_run else summary)
        return

    objs, skipped = extract.load(source)
    path, breaks = extract.active_path(objs)
    by_uuid = {o["uuid"]: o for o in objs if "uuid" in o}
    intervals = extract.split_intervals(path, by_uuid)
    if not intervals:
        emit({"ok": False, "message": "The walk found no conversation entry in %s." % source})
        return
    n = len(intervals)
    try:
        rendered, carried_by = extract.select_intervals(intervals, words, ranges, False)
    except ValueError as error:
        emit({"ok": False, "message": str(error)})
        return
    renderer = extract.Renderer(path, breaks, by_uuid, topics, a.cap, a.meta)
    live = {n} & rendered
    selected_all = (set(rendered), dict(carried_by))

    def limit(last=None, budget=None):
        return extract.limit_intervals(intervals, renderer, selected_all[0], selected_all[1],
                                       last, budget, keep=live)

    def holds_phrase(selected, held):
        phrase = "%s of %d (%s)" % (counted("interval", selected), n, ", ".join(topics))
        if held:
            phrase += (", and %s through the pseudocompaction summaries it carries"
                       % counted("interval", held))
        return phrase

    def summary_of(selected, held, kept):
        records, _ = renderer.assemble(intervals, selected, kept)
        holds = [iv["start"] for iv in intervals if iv["k"] in selected or iv["k"] in held]
        head = {"r": "head", "pseudocompact": "reingest", "src": source, "topics": list(topics),
                "holds": holds, "at": now_utc(), "legend": LEGEND}
        line = ("%s/pseudocompact replaced the context at %s with the conversation rendered from "
                "the transcript %s: %s." % (extract.MARKER, now_local(), source,
                                            holds_phrase(selected, held)))
        return line + "\n" + json.dumps(head, ensure_ascii=False, separators=(",", ":")) + "\n" + "".join(
            extract.jsonl(rec) for rec in records)

    before = rendered | set(carried_by)
    kept, why = None, None
    if a.last is not None:
        rendered, carried_by, kept = limit(last=a.last)
        why = "--last %d" % a.last
    elif a.budget is not None and a.intervals is None:
        share = int(a.budget * DEFAULT_SHARE)
        rendered, carried_by, kept = limit(budget=share)
        why = ("the size limit, half of the room (%s tokens), which leaves the conversation the "
               "other half to go on in" % extract.ktok(share * 4))
    limited = before - kept if kept is not None else set()

    summary = summary_of(rendered, carried_by, kept)
    nbytes = len(summary.encode("utf-8"))
    tokens = nbytes // 4
    table = extract.interval_table(intervals, renderer, rendered, carried_by, False,
                                   limited=limited)
    notes = ["note: line %d of the transcript is not JSON and was skipped" % k for k in skipped]
    # The COVERAGE lines say what the rendering lacks. REPAIRED lines, compaction cycles the walk
    # mended with a recorded or proven join, need nothing from the person and stay out.
    coverage = extract.coverage_lines(objs, path, breaks, lambda o: not o.get("isSidechain"))
    notes += coverage[:next((i for i, t in enumerate(coverage) if t.startswith("REPAIRED")),
                            len(coverage))]
    report = {"ok": True, "dry_run": a.dry_run, "tokens": tokens, "budget": a.budget,
              "src": source, "intervals": [
                  {"k": iv["k"], "opened": iv["opened"], "from": iv["from"], "to": iv["to"],
                   "tokens": renderer.size(iv) // 4,
                   "status": extract.status_of(iv["k"], n, rendered, carried_by, False, limited)}
                  for iv in intervals]}

    if a.budget is not None and tokens > a.budget:
        report["ok"] = False
        # The largest --last that fits, the newest intervals first.
        fit = None
        for last in range(len(rendered | set(carried_by)) - 1, 0, -1):
            selected, held, kept_here = limit(last=last)
            size_bytes = len(summary_of(selected, held, kept_here).encode("utf-8"))
            if size_bytes // 4 <= a.budget:
                fit = (last, size_bytes)
                break
        advice = ("--last %d fits (%s tokens)." % (fit[0], extract.ktok(fit[1])) if fit else
                  "Not even the live interval alone fits; narrower --topics or a smaller --cap "
                  "would make it smaller.")
        report["message"] = "\n".join(
            ["The rendering of %s comes to %s tokens, and the context has room for %s. %s"
             % (holds_phrase(rendered, carried_by), extract.ktok(nbytes),
                extract.ktok(a.budget * 4), advice), "", "INTERVALS:"] + table + notes)
        emit(report)
        return

    size = "%s tokens" % extract.ktok(nbytes)
    if a.budget is not None:
        size += " of the %s the context has room for" % extract.ktok(a.budget * 4)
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
    emit(report, None if a.dry_run else summary)


if __name__ == "__main__":
    main()
