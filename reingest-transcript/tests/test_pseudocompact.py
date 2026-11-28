import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parents[1]
SCRIPT = HERE / "pseudocompact" / "pseudocompact.py"
SPEC = importlib.util.spec_from_file_location("reingest_extract", HERE / "extract.py")
extract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(extract)
PC_SPEC = importlib.util.spec_from_file_location("pseudocompact", SCRIPT)
pseudocompact = importlib.util.module_from_spec(PC_SPEC)
PC_SPEC.loader.exec_module(pseudocompact)


def turn(uuid, parent, role, text, **extra):
    return {"uuid": uuid, "parentUuid": parent, "type": role, "isSidechain": False,
            "message": {"role": role, "content": text}, **extra}


def boundary(uuid, last, trigger="manual"):
    return {"uuid": uuid, "parentUuid": None, "logicalParentUuid": last, "type": "system",
            "subtype": "compact_boundary", "isSidechain": False,
            "compactMetadata": {"trigger": trigger}}


def run(objects, *args):
    """Run pseudocompact.py on a transcript; returns the report and the summary's text, or None
    when it printed only the report."""
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "session.jsonl"
        source.write_text("".join(json.dumps(record) + "\n" for record in objects))
        completed = subprocess.run([sys.executable, str(SCRIPT), str(source), *args],
                                   check=True, text=True, capture_output=True)
    first, _, rest = completed.stdout.partition("\n")
    return json.loads(first), (rest or None)


def compacted(objects, summary, boundary_uuid, summary_uuid):
    """`objects` followed by what Claude Code writes when the pseudocompact-compaction plugin
    hands it `summary`: a compact_boundary whose logicalParentUuid names the last record, then
    the summary as a plain user message under the boundary."""
    last = objects[-1]["uuid"]
    return objects + [boundary(boundary_uuid, last),
                      turn(summary_uuid, boundary_uuid, "user", summary.rstrip("\n"))]


class SummaryTests(unittest.TestCase):
    def session(self):
        return [
            turn("u1", None, "user", "first prompt", origin={"kind": "human"}),
            turn("a1", "u1", "assistant", "first answer"),
        ]

    def test_the_summary_is_a_marker_line_a_head_record_and_the_records(self):
        report, summary = run(self.session())
        self.assertTrue(report["ok"])
        lines = summary.splitlines()
        self.assertTrue(lines[0].startswith(extract.MARKER))
        self.assertIn("the context was replaced with interval 1 of 1, rendered from the transcript. "
                      "Topics: user, assistant, tool-call-descr.", lines[0])
        head = json.loads(lines[1])
        self.assertEqual((head["r"], head["pseudocompact"], head["holds"]), ("head", "reingest", ["u1"]))
        self.assertIn("r says what it is", head["legend"])
        # The legend gives the command that reads a call's input and result back.
        self.assertIn("extract.py <src> OUT --topics tool-calls,tool-results", head["legend"])
        records = [json.loads(line) for line in lines[2:]]
        self.assertEqual([(r["r"], r.get("i"), r.get("t")) for r in records],
                         [("interval", None, None), ("user", 1, "first prompt"),
                          ("asst", 2, "first answer")])
        self.assertIn("the summary holds interval 1 of 1", report["message"])

    def test_a_dry_run_prints_the_report_alone(self):
        report, summary = run(self.session(), "--dry-run", "--budget", "100000")
        self.assertTrue(report["ok"] and report["dry_run"])
        self.assertIsNone(summary)
        self.assertIn("the summary would hold", report["message"])
        self.assertIn("opened by", report["message"])

    def test_truncate_prints_only_a_notice_and_its_head_record(self):
        report, summary = run(self.session(), "--truncate")
        lines = summary.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("the context was cleared and replaced with this notice", lines[0])
        self.assertEqual(json.loads(lines[1])["pseudocompact"], "truncate")

    def test_a_bad_option_is_refused_in_the_json_report(self):
        report, summary = run(self.session(), "--topics", "everything")
        self.assertFalse(report["ok"])
        self.assertIn("unknown topic everything", report["message"])
        self.assertIsNone(summary)

    def test_a_second_pseudocompaction_copies_the_first(self):
        first = self.session()
        _, summary = run(first)
        after = compacted(first, summary, "B1", "P1") + [
            turn("u2", "P1", "user", "second prompt", origin={"kind": "human"}),
            turn("a2", "u2", "assistant", "second answer"),
        ]
        report, summary = run(after)
        self.assertIn("intervals 1-2 of 2", report["message"])
        self.assertIn("  copied      interval 1, from the summary of the pseudocompaction that "
                      "opened interval 2", report["message"])
        lines = summary.splitlines()
        self.assertEqual(json.loads(lines[1])["holds"], ["u1", "B1"])
        # The records copied from the first summary keep their lines in the transcript, 1 and
        # 2; the boundary and the first summary are lines 3 and 4.
        texts = [(r["i"], r["t"]) for r in map(json.loads, lines[2:]) if "t" in r]
        self.assertEqual(texts, [(1, "first prompt"), (2, "first answer"), (5, "second prompt"),
                                 (6, "second answer")])
        # The first summary's records are copied one per line, not as escaped text inside a
        # single record, so the summary does not contain an escaped quote.
        self.assertNotIn('\\"', summary)


class CommandTests(unittest.TestCase):
    """The plugin's /pseudocompact passes the command's words to pseudocompact.py with --command,
    and pseudocompact.py parses them and gives the whole answer: the help, a refusal, a dry run's
    report or the summary to compact with."""

    def session(self):
        return [turn("u1", None, "user", "first prompt", origin={"kind": "human"}),
                turn("a1", "u1", "assistant", "first answer")]

    def command(self, words, answerer="yes"):
        return run(self.session(), "--command=" + words, "--answerer=" + answerer)

    def test_help_lists_every_option(self):
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_file_location("pseudocompact_script", SCRIPT))
        module.__spec__.loader.exec_module(module)
        for words in ("--help", "-h", "help", "--dry-run --help"):
            report, summary = self.command(words)
            self.assertEqual((report["ok"], report["kind"], summary), (True, "help", None))
            for flag, _, _, _ in module.COMMAND_OPTIONS:
                self.assertIn(flag, report["message"])

    def test_invalid_options_and_values_are_refused_with_a_pointer_to_the_help(self):
        cases = {
            "--everything": "--everything is not an option of /pseudocompact.",
            "--truncate --topics user": "--truncate writes only a notice",
            "--keep-fork-point": "--keep-fork-point goes with --agent.",
            "--force": "--force goes with --agent.",
            "--agent a1 --move-fork-point --keep-fork-point":
                "--move-fork-point and --keep-fork-point do not go together.",
            "--last two": "--last takes a whole number, not two.",
            "--meta some": "--meta takes stub, drop or keep, not some.",
            "--topics tools": "Unknown topic tools",
            "--last": "--last needs a value.",
            "--dry-run=x": "--dry-run does not take a value.",
            "--dry": "--dry is not an option of /pseudocompact.",
        }
        for words, start in cases.items():
            report, summary = self.command(words)
            self.assertEqual((report["ok"], report["kind"], summary), (False, "refused", None), words)
            self.assertTrue(report["message"].startswith(start), words)
            self.assertTrue(report["message"].endswith("/pseudocompact --help lists the options."), words)

    def test_without_the_pseudocompact_compaction_plugin_only_a_dry_run_goes_ahead(self):
        report, summary = self.command("", answerer="no")
        self.assertEqual((report["ok"], report["kind"], summary), (False, "refused", None))
        self.assertIn("the pseudocompact-compaction plugin, which hands the rendering to Claude "
                      "Code, is not loaded", report["message"])
        self.assertTrue(report["message"].endswith("and run /reload-plugins."))
        report, summary = self.command("--dry-run", answerer="no")
        self.assertEqual((report["ok"], report["kind"], summary), (True, "dry-run", None))

    def test_the_answer_of_kind_compact_comes_with_the_summary_and_a_message_for_after_it(self):
        report, summary = self.command("")
        self.assertEqual((report["ok"], report["kind"]), (True, "compact"))
        self.assertTrue(summary.startswith(extract.MARKER))
        self.assertTrue(report["done"].startswith("Pseudocompacted"))
        report, summary = self.command("--truncate")
        self.assertEqual(report["kind"], "compact")
        self.assertIn("the context was cleared and replaced with this notice", summary)
        self.assertTrue(report["message"].startswith("The notice is ready."))


class NoCutTests(unittest.TestCase):
    """/pseudocompact --no-cut renders what the context lacks and adds it, without a compaction."""

    def after_compaction(self):
        # Interval 1, an automatic compaction whose summary does not contain it, and interval 2.
        return [
            turn("u1", None, "user", "the code word is HERON", origin={"kind": "human"}),
            turn("a1", "u1", "assistant", "noted"),
            boundary("B1", "a1", "auto"),
            turn("S1", "B1", "user", "This session is being continued from a previous "
                 "conversation.", isCompactSummary=True),
            turn("u2", "S1", "user", "second prompt", origin={"kind": "human"}),
            turn("a2", "u2", "assistant", "second answer"),
        ]

    def command(self, objects, words, *args):
        return run(objects, "--command=" + words, "--answerer=no", *args)

    def test_it_renders_the_intervals_the_context_lacks_and_leaves_out_the_live_one(self):
        report, summary = self.command(self.after_compaction(), "--no-cut", "--free=100000")
        self.assertEqual((report["ok"], report["kind"]), (True, "reingest"))
        # The plugin passes the free space it measured, and gives the rendering's size in the
        # window line it adds after the first line.
        self.assertEqual(report["window"], "adds")
        self.assertTrue(report["message"].startswith(
            "Reingested: the context now also holds interval 1 of 2.\n"), report["message"])
        self.assertNotIn("free space", report["message"])
        lines = summary.splitlines()
        self.assertIn("/pseudocompact --no-cut added interval 1 of 2 to the context, rendered "
                      "from the transcript", lines[0])
        head = json.loads(lines[1])
        self.assertEqual((head["pseudocompact"], head["holds"]), ("added", ["u1"]))
        self.assertIn("the code word is HERON", summary)
        self.assertNotIn("second prompt", summary)

    def test_an_added_rendering_does_not_start_an_interval(self):
        report, summary = self.command(self.after_compaction(), "--no-cut")
        objects = self.after_compaction() + [
            turn("X1", "a2", "user", summary.rstrip("\n"), isMeta=True)]
        path, _ = extract.active_path(objects)
        intervals = extract.split_intervals(path, {o["uuid"]: o for o in objects})
        self.assertEqual([iv["opened"] for iv in intervals], ["session start", "compaction (auto)"])

    def test_a_second_no_cut_does_not_add_what_the_first_added(self):
        _, summary = self.command(self.after_compaction(), "--no-cut")
        objects = self.after_compaction() + [
            turn("X1", "a2", "user", summary.rstrip("\n"), isMeta=True),
            turn("u3", "X1", "user", "third prompt", origin={"kind": "human"})]
        report, again = self.command(objects, "--no-cut --dry-run")
        self.assertEqual((report["kind"], again), ("nothing", None))
        report, _ = self.command(objects, "--dry-run --intervals 1")
        self.assertIn("rendered", report["message"])

    def test_nothing_is_added_when_the_context_lacks_no_interval(self):
        session = [turn("u1", None, "user", "only prompt", origin={"kind": "human"}),
                   turn("a1", "u1", "assistant", "only answer")]
        report, summary = self.command(session, "--no-cut")
        self.assertEqual((report["kind"], summary), ("nothing", None))
        self.assertEqual(report["message"],
                         "Nothing added: the context already holds every interval of this "
                         "conversation (1).")

    def test_intervals_the_live_summary_contains_are_in_the_context_already(self):
        first = [turn("u1", None, "user", "first prompt", origin={"kind": "human"}),
                 turn("a1", "u1", "assistant", "first answer")]
        _, summary = run(first)
        objects = compacted(first, summary, "B1", "P1") + [
            turn("u2", "P1", "user", "second prompt", origin={"kind": "human"})]
        report, added = self.command(objects, "--no-cut")
        self.assertEqual((report["kind"], added), ("nothing", None))

    def test_it_fits_in_half_of_the_free_space_and_says_when_nothing_fits(self):
        report, _ = self.command(self.after_compaction(), "--no-cut", "--free=40")
        self.assertEqual(report["kind"], "refused")
        self.assertIn("Not reingested: interval 1, the newest one the context lacks", report["message"])
        self.assertIn("more than half of the context's free space", report["message"])

    def test_a_dry_run_changes_nothing(self):
        report, summary = self.command(self.after_compaction(), "--no-cut --dry-run")
        self.assertEqual((report["kind"], summary), ("dry-run", None))
        self.assertIn("Dry run, nothing changed: the context would also hold interval 1 of 2",
                      report["message"])

    def test_it_does_not_go_with_truncate_or_keep_fork_point(self):
        for words, text in (("--no-cut --truncate", "do not go together"),
                            ("--no-cut --agent a1 --keep-fork-point", "--keep-fork-point goes with a cut")):
            report, _ = self.command(self.after_compaction(), words)
            self.assertEqual(report["kind"], "refused", words)
            self.assertIn(text, report["message"])


class OptionsTableTests(unittest.TestCase):
    def test_it_lists_every_option_with_its_completion(self):
        completed = subprocess.run([sys.executable, str(SCRIPT), "--options-json"],
                                   check=True, text=True, capture_output=True)
        table = json.loads(completed.stdout)
        by_flag = {o["flag"]: o for o in table["options"]}
        self.assertEqual(list(by_flag)[:3], ["--dry-run", "--no-cut", "--truncate"])
        self.assertEqual(by_flag["--meta"]["complete"], {"kind": "words", "words": ["stub", "drop", "keep"]})
        self.assertEqual(by_flag["--topics"]["complete"]["words"], list(extract.TOPICS) + ["all"])
        self.assertEqual(by_flag["--intervals"]["complete"]["words"], list(extract.INTERVAL_WORDS))
        self.assertEqual(by_flag["--agent"]["complete"]["kind"], "agents")
        self.assertIsNone(by_flag["--last"]["complete"])
        self.assertIn("--help", table["help"])


class SeriesTests(unittest.TestCase):
    """A conversation pseudocompacted twice, each summary added as compacted() adds it, so that it
    has three intervals."""

    def series(self):
        objects = [turn("u1", None, "user", "one", origin={"kind": "human"}),
                   turn("a1", "u1", "assistant", "answer one")]
        for k, words in ((2, "two"), (3, "three")):
            _, summary = run(objects)
            objects = compacted(objects, summary, "B%d" % (k - 1), "P%d" % (k - 1)) + [
                turn("u%d" % k, "P%d" % (k - 1), "user", words, origin={"kind": "human"}),
                turn("a%d" % k, "u%d" % k, "assistant", "answer " + words)]
        return objects

    def test_each_record_of_the_next_summary_is_under_its_own_intervals_marker(self):
        _, summary = run(self.series())
        owner, owned = None, []
        for rec in map(json.loads, summary.splitlines()[2:]):
            if rec["r"] == "interval":
                owner = rec["k"]
            elif "t" in rec:
                owned.append((owner, rec["t"]))
        self.assertEqual(owned, [(1, "one"), (1, "answer one"), (2, "two"), (2, "answer two"),
                                 (3, "three"), (3, "answer three")])

    def test_rendering_every_interval_shows_each_record_once(self):
        objects = self.series()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "session.jsonl"
            output = Path(directory) / "out.jsonl"
            source.write_text("".join(json.dumps(record) + "\n" for record in objects))
            subprocess.run([sys.executable, str(HERE / "extract.py"), str(source), str(output),
                            "--intervals", "all"], check=True, capture_output=True)
            records = [json.loads(line) for line in output.read_text().splitlines()]
        texts = [r["t"] for r in records if r["r"] in ("user", "asst")]
        self.assertEqual(texts, ["one", "answer one", "two", "answer two", "three", "answer three"])


class LimitTests(unittest.TestCase):
    def session(self, intervals=4, words=400):
        objects, last = [], None
        for k in range(1, intervals + 1):
            if last is not None:
                objects += [boundary("B%d" % k, last, "auto"),
                            turn("S%d" % k, "B%d" % k, "user", "summary %d" % k,
                                 isCompactSummary=True)]
                last = "S%d" % k
            objects.append(turn("u%d" % k, last, "user", ("prompt %d " % k) * words,
                                origin={"kind": "human"}))
            objects.append(turn("a%d" % k, "u%d" % k, "assistant", "answer %d" % k))
            last = "a%d" % k
        return objects

    def test_the_default_keeps_the_newest_intervals_within_half_the_budget(self):
        # Each interval renders to about 1.9k tokens. Two of them and the summary's first two
        # lines come to about 4.6k, within half of 10000; three would come to about 6.5k.
        report, summary = run(self.session(), "--budget", "10000")
        self.assertTrue(report["ok"])
        self.assertIn("intervals 3-4 of 4", report["message"])
        self.assertIn("  left out    intervals 1-2, to keep half of the room free",
                      report["message"])
        self.assertEqual([r["status"] for r in report["intervals"]],
                         ["left out by the limit", "left out by the limit",
                          "rendered", "rendered"])

    def test_with_the_sizes_the_plugin_measured_the_report_leaves_them_to_its_window_line(self):
        # /pseudocompact passes the room when it could measure the session's context, and puts a
        # line that splits the window after the report's first line. The report then gives neither
        # the rendering's size nor the room, and its reason for leaving intervals out names the
        # room's size.
        sizes = ("--budget", "10000", "--free", "10000", "--limit", "12000")
        report, _ = run(self.session(), "--command=--dry-run", "--answerer=yes", *sizes)
        self.assertEqual((report["kind"], report["window"]), ("dry-run", "replaces"))
        self.assertEqual(report["message"].split("\n")[0],
                         "Dry run, nothing changed: the context would hold intervals 3-4 of 4.")
        self.assertNotIn("  room", report["message"])
        self.assertIn("  left out    intervals 1-2, to keep half of the ~10k tokens that messages "
                      "can take before auto-compaction free for the conversation",
                      report["message"])
        report, summary = run(self.session(), "--command=", "--answerer=yes", *sizes)
        self.assertEqual((report["kind"], report["window"]), ("compact", "replaces"))
        self.assertTrue(report["message"].startswith("The rendering is ready. The compaction"))
        self.assertEqual(report["done"].split("\n")[0],
                         "Pseudocompacted: the context now holds intervals 3-4 of 4.")
        report, _ = run(self.session(), "--command=--truncate", "--answerer=yes", *sizes)
        self.assertEqual((report["kind"], report["window"]), ("compact", "replaces"))
        # Without the sizes, the report gives the rendering's size itself.
        report, _ = run(self.session(), "--command=", "--answerer=yes")
        self.assertNotIn("window", report)
        self.assertRegex(report["done"].split("\n")[0],
                         r"^Pseudocompacted: the context now holds intervals 1-4 of 4, ~\d+\.\dk tokens\.$")

    def test_narrower_topics_fit_more_intervals(self):
        report, _ = run(self.session(), "--budget", "10000", "--topics", "assistant")
        self.assertIn("intervals 1-4 of 4,", report["message"])
        self.assertIn("  topics      assistant\n", report["message"])

    def test_the_live_interval_stays_when_it_takes_more_than_half_the_room(self):
        # The live interval renders to about 14k tokens: more than half of 18000, but less than
        # 18000.
        report, _ = run(self.session(intervals=2, words=3000), "--budget", "18000")
        self.assertTrue(report["ok"])
        self.assertIn("interval 2 of 2", report["message"])
        self.assertIn("  left out    interval 1, to keep half of the room free", report["message"])

    def test_a_rendering_larger_than_the_budget_is_refused_and_names_the_last_n_that_fits(self):
        report, summary = run(self.session(), "--budget", "5000", "--intervals", "all")
        self.assertFalse(report["ok"])
        self.assertIsNone(summary)
        self.assertIn("  fits        --intervals all --last 2, at", report["message"])
        report, _ = run(self.session(), "--budget", "5000", "--last", "2")
        self.assertTrue(report["ok"])
        self.assertIn("  left out    intervals 1-2, by --last 2", report["message"])


class WriteTests(unittest.TestCase):
    """--write appends a pseudocompaction to the transcript of a session or subagent that is not
    running. Each test runs pseudocompact.py with HOME set to a temporary folder, so the session
    lookups and the check for a running session see only the test's files."""

    SESSION = "11111111-2222-4333-8444-555555555555"

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.project = Path(self.home.name) / ".claude" / "projects" / "-tmp"
        self.project.mkdir(parents=True)

    def write_file(self, path, objects):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in objects))
        return path

    def run_cli(self, *args):
        completed = subprocess.run([sys.executable, str(SCRIPT), *args, "--write"],
                                   text=True, capture_output=True,
                                   env={**os.environ, "HOME": self.home.name})
        return completed.returncode, completed.stdout + completed.stderr

    def records(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def main_session(self, tail=()):
        return self.write_file(self.project / ("%s.jsonl" % self.SESSION), [
            turn("u1", None, "user", "main prompt", sessionId=self.SESSION, origin={"kind": "human"}),
            turn("a1", "u1", "assistant", "main answer", sessionId=self.SESSION),
            *tail,
            {"type": "last-prompt", "lastPrompt": "main prompt", "leafUuid": "a1",
             "sessionId": self.SESSION},
        ])

    def test_a_main_session_gets_a_boundary_the_summary_and_a_last_prompt_record(self):
        path = self.main_session()
        code, out = self.run_cli(str(path))
        self.assertEqual(code, 0, out)
        boundary, summary, last = self.records(path)[-3:]
        self.assertEqual((boundary["subtype"], boundary["parentUuid"], boundary["logicalParentUuid"]),
                         ("compact_boundary", None, "a1"))
        self.assertEqual(summary["parentUuid"], boundary["uuid"])
        self.assertTrue(summary["message"]["content"].startswith(extract.MARKER))
        self.assertEqual((last["type"], last["leafUuid"], last["lastPrompt"]),
                         ("last-prompt", summary["uuid"], "main prompt"))
        self.assertIn("truncate -s", out)
        # A second write copies the first.
        code, out = self.run_cli(str(path))
        self.assertEqual(code, 0, out)
        self.assertIn("intervals 1-2 of 2", out)
        self.assertIn("  copied      interval 1, from the summary of the pseudocompaction that "
                      "opened interval 2", out)
        self.assertIn("Pseudocompacted: the session resumes with intervals 1-2 of 2", out)

    def test_a_running_session_is_refused(self):
        path = self.main_session()
        sessions = Path(self.home.name) / ".claude" / "sessions"
        sessions.mkdir(parents=True)
        pid = os.getpid()
        (sessions / ("%d.json" % pid)).write_text(json.dumps({"pid": pid, "sessionId": self.SESSION}))
        size = path.stat().st_size
        code, out = self.run_cli(str(path))
        self.assertEqual(code, 1)
        self.assertIn("runs in process %d" % pid, out)
        self.assertEqual(path.stat().st_size, size)

    def test_truncate_writes_the_notice(self):
        path = self.main_session()
        code, out = self.run_cli(str(path), "--truncate")
        self.assertEqual(code, 0, out)
        summary = self.records(path)[-2]
        self.assertIn("the context was cleared and replaced with this notice",
                      summary["message"]["content"])

    LONG_AGO = "2000-01-01T00:00:00.000Z"

    def agent_file(self, name, objects, written=None):
        """A worker's transcript. Its records without a timestamp get `written`, by default long
        ago, so the worker counts as stopped; a test of a worker that is still running passes
        a recent time."""
        stamp = written or self.LONG_AGO
        objects = [o if "timestamp" in o or "uuid" not in o else {**o, "timestamp": stamp}
                   for o in objects]
        return self.write_file(self.project / self.SESSION / "subagents" / name, objects)

    @staticmethod
    def now_stamp():
        return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    def test_a_worker_gets_the_boundary_and_summary_with_its_agent_id(self):
        self.main_session()
        path = self.agent_file("agent-aw1.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="aw1", sessionId=self.SESSION),
            turn("w2", "w1", "assistant", "done", isSidechain=True, agentId="aw1", sessionId=self.SESSION),
        ])
        code, out = self.run_cli(self.SESSION, "--agent", "aw1")
        self.assertEqual(code, 0, out)
        boundary, summary = self.records(path)[-2:]
        self.assertEqual((boundary["subtype"], boundary["agentId"], boundary["isSidechain"]),
                         ("compact_boundary", "aw1", True))
        self.assertEqual((summary["parentUuid"], summary["agentId"]), (boundary["uuid"], "aw1"))
        content = summary["message"]["content"].splitlines()
        self.assertTrue(content[0].startswith("[pseudocompact] You are subagent aw1."))
        self.assertEqual(json.loads(content[-1])["r"], "resume")
        self.assertTrue(json.loads(content[-1])["t"].startswith("You are subagent aw1."))
        self.assertIn("  resume      SendMessage to aw1; it starts from the summary", out)

    def test_a_fork_gets_a_new_fork_context_ref_and_the_summary_without_a_boundary(self):
        # The parent's newest response waits on a tool call, as it does while the parent runs
        # pseudocompact.py, so the fork's inherited conversation ends before that response, at u3.
        waiting = [turn("u2", "a1", "user", "second prompt", sessionId=self.SESSION,
                        origin={"kind": "human"}),
                   turn("a2", "u2", "assistant", "second answer", sessionId=self.SESSION),
                   turn("u3", "a2", "user", "third prompt", sessionId=self.SESSION,
                        origin={"kind": "human"}),
                   {"uuid": "a3", "parentUuid": "u3", "type": "assistant", "isSidechain": False,
                    "sessionId": self.SESSION,
                    "message": {"role": "assistant", "id": "m3", "content": [
                        {"type": "tool_use", "id": "c9", "name": "Bash", "input": {"command": "x"}}]}}]
        self.main_session(waiting)
        path = self.agent_file("agent-fork-af1.jsonl", [
            {"type": "fork-context-ref", "agentId": "af1", "parentSessionId": self.SESSION,
             "parentLastUuid": "a1"},
            turn("f0", None, "user", "<fork-boilerplate>\nearlier fork\n</fork-boilerplate>",
                 isSidechain=True, agentId="af1", sessionId=self.SESSION),
            turn("f1", "f0", "user", "<fork-boilerplate>\nx\n</fork-boilerplate>\n\nYour directive: go",
                 isSidechain=True, agentId="af1", sessionId=self.SESSION),
            turn("f2", "f1", "assistant", "fork work", isSidechain=True, agentId="af1",
                 sessionId=self.SESSION),
        ])
        code, out = self.run_cli(self.SESSION, "--agent", "af1", "--move-fork-point")
        self.assertEqual(code, 0, out)
        self.assertIn("  fork point  moved to the parent's newest message, as --move-fork-point asks", out)
        ref, summary = self.records(path)[-2:]
        self.assertEqual((ref["type"], ref["parentLastUuid"]), ("fork-context-ref", "u3"))
        self.assertEqual((summary["type"], summary["parentUuid"], summary["logicalParentUuid"]),
                         ("user", None, "f2"))
        self.assertNotIn("compact_boundary", [r.get("subtype") for r in self.records(path)])
        first, head, *rendered = summary["message"]["content"].split("\n")
        # The summary says which agent reads it, that the conversation in front of it is the
        # parent's, and where the agent's own conversation starts.
        identity = "You are subagent af1, the final fork in this history."
        self.assertTrue(first.startswith(extract.MARKER + identity), first)
        self.assertIn("from parent session %s and now runs to " % self.SESSION, first)
        self.assertIn("; before this pseudocompaction it ended at ", first)
        self.assertIn(" your context was replaced with interval 1 of 1", first)
        self.assertTrue(first.endswith(pseudocompact.OWN_FORK_NOTE), first)
        records = [json.loads(line) for line in rendered if line]
        self.assertEqual([(r.get("own"), r["i"]) for r in records if r["r"] == "fork"],
                         [(None, 2), (True, 3)])
        self.assertEqual(records[-2]["t"], "fork work")
        self.assertEqual(records[-1]["r"], "resume")
        self.assertTrue(records[-1]["t"].startswith(identity))
        # With --keep-fork-point, the write does not add a fork-context-ref, so the last one
        # still names u3.
        code, out = self.run_cli(self.SESSION, "--agent", "af1", "--keep-fork-point")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["parentLastUuid"] for r in self.records(path)
                          if r.get("type") == "fork-context-ref"], ["a1", "u3"])
        first, head, *rendered = self.records(path)[-1]["message"]["content"].splitlines()
        self.assertIn("where it ended before", first)
        kinds = [json.loads(line)["r"] for line in rendered]
        self.assertIn("copied", kinds)
        self.assertEqual(kinds.count("resume"), 1)
        self.assertEqual(kinds[-1], "resume")

        # The role stays explicit even when the selected intervals omit the original directive.
        code, out = self.run_cli(self.SESSION, "--agent", "af1", "--last", "1")
        self.assertEqual(code, 0, out)
        first, head, *rendered = self.records(path)[-1]["message"]["content"].splitlines()
        self.assertIn(identity, first)
        self.assertNotIn(pseudocompact.OWN_FORK_NOTE, first)
        self.assertIn(identity, json.loads(rendered[-1])["t"])

    def test_truncated_worker_keeps_its_role(self):
        self.main_session()
        path = self.agent_file("agent-aw1.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="aw1", sessionId=self.SESSION),
        ])
        code, out = self.run_cli(self.SESSION, "--agent", "aw1", "--truncate")
        self.assertEqual(code, 0, out)
        notice, head, footer = self.records(path)[-1]["message"]["content"].splitlines()
        self.assertIn("You are subagent aw1.", notice)
        self.assertEqual(json.loads(head)["pseudocompact"], "truncate")
        self.assertIn("You are subagent aw1.", json.loads(footer)["t"])

    def test_no_cut_appends_the_rendering_after_a_workers_newest_record(self):
        self.main_session()
        path = self.agent_file("agent-aw3.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="aw3", sessionId=self.SESSION),
            turn("w2", "w1", "assistant", "first answer", isSidechain=True, agentId="aw3", sessionId=self.SESSION),
            {"uuid": "B1", "parentUuid": None, "logicalParentUuid": "w2", "type": "system",
             "subtype": "compact_boundary", "isSidechain": True, "agentId": "aw3",
             "sessionId": self.SESSION, "compactMetadata": {"trigger": "auto", "preTokens": 9000}},
            turn("S1", "B1", "user", "This session is being continued from a previous conversation.",
                 isSidechain=True, agentId="aw3", sessionId=self.SESSION, isCompactSummary=True),
            turn("w3", "S1", "assistant", "after the compaction", isSidechain=True, agentId="aw3",
                 sessionId=self.SESSION),
        ])
        code, out = self.run_cli(self.SESSION, "--agent", "aw3", "--no-cut")
        self.assertEqual(code, 0, out)
        added = self.records(path)[-1]
        self.assertEqual((added["parentUuid"], added["agentId"], added["isMeta"], added["type"]),
                         ("w3", "aw3", True, "user"))
        self.assertIn("first answer", added["message"]["content"])
        self.assertNotIn("after the compaction", added["message"]["content"])
        self.assertIn("You are subagent aw3.",
                      json.loads(added["message"]["content"].splitlines()[-1])["t"])
        self.assertIn("Reingested: agent aw3's context now also holds interval 1 of 2", out)
        self.assertIn("  resume      SendMessage to aw3; it resumes with its context and the "
                      "rendering after it", out)

    def test_agents_json_lists_the_stopped_agents_with_their_metadata(self):
        self.main_session()
        done = self.agent_file("agent-adone1.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="adone1", sessionId=self.SESSION)])
        (done.parent / "agent-adone1.meta.json").write_text(json.dumps(
            {"agentType": "general-purpose", "description": "check the parser", "name": "parser",
             "finished": True}))
        self.agent_file("agent-abusy2.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="abusy2", sessionId=self.SESSION)])
        completed = subprocess.run([sys.executable, str(SCRIPT), "--agents-json", self.SESSION],
                                   check=True, text=True, capture_output=True,
                                   env={**os.environ, "HOME": self.home.name})
        rows = json.loads(completed.stdout)
        self.assertEqual([(r["id"], r["name"], r["description"]) for r in rows],
                         [("adone1", "parser", "check the parser")])

    def fork_with_parent(self, agent, response_age, lifetime="ephemeral_1h_input_tokens"):
        """A parent whose newest response, `response_age` seconds old (None: no response that
        used the cache), wrote its cache with `lifetime`, and a fork of it whose fork point
        is the parent's first message."""
        response = {"uuid": "a1", "parentUuid": "u1", "type": "assistant", "isSidechain": False,
                    "sessionId": self.SESSION,
                    "message": {"role": "assistant", "id": "pm1", "content": "main answer"}}
        if response_age is not None:
            when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
                seconds=response_age)
            response["timestamp"] = when.isoformat().replace("+00:00", "Z")
            response["message"]["usage"] = {"cache_read_input_tokens": 9000,
                                            "cache_creation_input_tokens": 100,
                                            "cache_creation": {lifetime: 100}}
        self.write_file(self.project / ("%s.jsonl" % self.SESSION), [
            turn("u1", None, "user", "main prompt", sessionId=self.SESSION,
                 origin={"kind": "human"}), response,
            {"type": "last-prompt", "lastPrompt": "main prompt", "leafUuid": "a1",
             "sessionId": self.SESSION}])
        return self.agent_file("agent-%s.jsonl" % agent, [
            {"type": "fork-context-ref", "agentId": agent, "parentSessionId": self.SESSION,
             "parentLastUuid": "u1"},
            turn("f1", None, "user", "<fork-boilerplate>\nx\n</fork-boilerplate>\n\nYour directive: go",
                 isSidechain=True, agentId=agent, sessionId=self.SESSION),
            turn("f2", "f1", "assistant", "fork work", isSidechain=True, agentId=agent,
                 sessionId=self.SESSION)])

    def fork_points(self, path):
        return [r["parentLastUuid"] for r in self.records(path) if r.get("type") == "fork-context-ref"]

    def test_auto_moves_the_fork_point_while_the_parents_cache_holds_its_conversation(self):
        path = self.fork_with_parent("aa1", response_age=120)
        code, out = self.run_cli(self.SESSION, "--agent", "aa1")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fork_points(path), ["u1", "a1"])
        self.assertIn("  fork point  moved to the parent's newest message: the parent's newest "
                      "response is 2 minutes old, within the hour its cache entries live", out)

    def test_auto_keeps_the_fork_point_once_the_parents_cache_has_expired(self):
        for agent, age, lifetime, reason in (
                ("aa2", 2 * 3600, "ephemeral_1h_input_tokens", "is 2 hours old, past the hour"),
                ("aa3", 600, "ephemeral_5m_input_tokens", "is 10 minutes old, past the five minutes"),
                ("aa4", None, None, "records no response that used its prompt cache")):
            path = self.fork_with_parent(agent, age, lifetime)
            code, out = self.run_cli(self.SESSION, "--agent", agent, "--dry-run")
            self.assertEqual(code, 0, out)
            self.assertIn("Dry run, nothing written", out)
            self.assertIn("  fork point  kept", out)
            self.assertIn(reason, out)
            code, out = self.run_cli(self.SESSION, "--agent", agent)
            self.assertEqual(code, 0, out)
            self.assertEqual(self.fork_points(path), ["u1"], agent)

    def worker_records(self, agent, *tail):
        return [turn("w1", None, "user", "brief", isSidechain=True, agentId=agent,
                     sessionId=self.SESSION), *tail]

    def call(self, uuid, parent, agent, call_id, **input_):
        return {"uuid": uuid, "parentUuid": parent, "type": "assistant", "isSidechain": True,
                "agentId": agent, "sessionId": self.SESSION,
                "message": {"role": "assistant", "id": "m" + uuid, "content": [
                    {"type": "tool_use", "id": call_id, "name": "Bash", "input": input_}]}}

    def result(self, uuid, parent, agent, call_id, text):
        return {"uuid": uuid, "parentUuid": parent, "type": "user", "isSidechain": True,
                "agentId": agent, "sessionId": self.SESSION,
                "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": call_id, "content": text}]}}

    def test_a_worker_waiting_on_a_tool_call_is_refused(self):
        self.main_session()
        path = self.agent_file("agent-aw2.jsonl", self.worker_records(
            "aw2", self.call("w2", "w1", "aw2", "c1", command="sleep 99")),
            written=self.now_stamp())
        size = path.stat().st_size
        code, out = self.run_cli(self.SESSION, "--agent", "aw2")
        self.assertEqual(code, 1)
        self.assertIn("may be mid-turn, waiting on tool call c1", out)
        self.assertEqual(path.stat().st_size, size)

    def test_a_worker_that_wrote_recently_is_refused_without_a_pending_call(self):
        # Its newest call has a result, so it may be waiting on the model's next response; the
        # file's own time does not count, only the time of the worker's newest record.
        self.main_session()
        path = self.agent_file("agent-aw4.jsonl", self.worker_records(
            "aw4", self.call("w2", "w1", "aw4", "c1", command="true"),
            self.result("w3", "w2", "aw4", "c1", "done")), written=self.now_stamp())
        size = path.stat().st_size
        code, out = self.run_cli(self.SESSION, "--agent", "aw4")
        self.assertEqual(code, 1)
        self.assertIn("may be mid-turn, waiting on the model's next response", out)
        self.assertIn("nothing on disk shows one", out)
        self.assertEqual(path.stat().st_size, size)
        # Its metadata saying it finished lets the write through.
        (path.parent / "agent-aw4.meta.json").write_text(json.dumps({"finished": True}))
        code, out = self.run_cli(self.SESSION, "--agent", "aw4")
        self.assertEqual(code, 0, out)

    def test_background_work_that_has_not_reported_back_is_refused_even_when_finished(self):
        self.main_session()
        started = "Command running in background with ID: bx1. Output is being written to: x"
        path = self.agent_file("agent-aw5.jsonl", self.worker_records(
            "aw5", self.call("w2", "w1", "aw5", "c1", command="ctest", run_in_background=True),
            self.result("w3", "w2", "aw5", "c1", started)))
        (path.parent / "agent-aw5.meta.json").write_text(json.dumps({"finished": True}))
        size = path.stat().st_size
        code, out = self.run_cli(self.SESSION, "--agent", "aw5")
        self.assertEqual(code, 1)
        self.assertIn("background work that has not reported back (tool call c1, task bx1)", out)
        self.assertEqual(path.stat().st_size, size)
        # Once its notification is in the transcript, the work has ended.
        records = self.records(path) + [{
            "uuid": "w4", "parentUuid": "w3", "type": "attachment", "isSidechain": True,
            "agentId": "aw5", "sessionId": self.SESSION, "timestamp": self.LONG_AGO,
            "attachment": {"type": "queued_command", "prompt": (
                "<task-notification>\n<task-id>bx1</task-id>\n<tool-use-id>c1</tool-use-id>\n"
                "<status>completed</status>\n</task-notification>")}}]
        self.write_file(path, records)
        code, out = self.run_cli(self.SESSION, "--agent", "aw5")
        self.assertEqual(code, 0, out)

    def test_force_writes_despite_the_findings_and_lists_each_one(self):
        # A worker that wrote just now and whose background work has not reported back.
        self.main_session()
        started = "Command running in background with ID: bx7. Output is being written to: x"
        path = self.agent_file("agent-aw7.jsonl", self.worker_records(
            "aw7", self.call("w2", "w1", "aw7", "c1", command="ctest", run_in_background=True),
            self.result("w3", "w2", "aw7", "c1", started)), written=self.now_stamp())
        size = path.stat().st_size
        code, out = self.run_cli(self.SESSION, "--agent", "aw7")
        self.assertEqual(code, 1)
        self.assertIn("stop that work first, or give --force to write anyway.", out)
        self.assertEqual(path.stat().st_size, size)
        code, out = self.run_cli(self.SESSION, "--agent", "aw7", "--force", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("Dry run, nothing written"), out)
        self.assertEqual(path.stat().st_size, size)
        code, out = self.run_cli(self.SESSION, "--agent", "aw7", "--force")
        self.assertEqual(code, 0, out)
        self.assertGreater(path.stat().st_size, size)
        self.assertIn("warning (--force): agent aw7 started background work that has not "
                      "reported back (tool call c1, task bx7)", out)
        self.assertIn("warning (--force): agent aw7 last wrote to its transcript", out)

    def test_the_undo_line_holds_only_while_nothing_was_appended(self):
        self.main_session()
        path = self.agent_file("agent-aw6.jsonl", self.worker_records(
            "aw6", turn("w2", "w1", "assistant", "done", isSidechain=True, agentId="aw6",
                        sessionId=self.SESSION)))
        before = path.stat().st_size
        completed = subprocess.run([sys.executable, str(SCRIPT), self.SESSION, "--agent", "aw6",
                                    "--write", "--json"], text=True, capture_output=True,
                                   env={**os.environ, "HOME": self.home.name})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        report = json.loads(completed.stdout.splitlines()[0])
        newest = [r for r in self.records(path) if r.get("uuid")][-1]
        self.assertEqual(report["undo"], {"truncateTo": before, "whileSize": path.stat().st_size,
                                          "whileLastUuid": newest["uuid"]})
        self.assertIn("truncate -s %d " % before, report["message"])
        self.assertIn("only while the file is still %d bytes" % path.stat().st_size,
                      report["message"])
        # A second write, right after the first, reads the worker's own records' times and
        # not the file's, so the first write's records do not make the worker look busy.
        code, out = self.run_cli(self.SESSION, "--agent", "aw6")
        self.assertEqual(code, 0, out)

if __name__ == "__main__":
    unittest.main()
