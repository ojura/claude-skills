import importlib.util
import json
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


def turn(uuid, parent, role, text, **extra):
    return {"uuid": uuid, "parentUuid": parent, "type": role, "isSidechain": False,
            "message": {"role": role, "content": text}, **extra}


def boundary(uuid, last, trigger="manual"):
    return {"uuid": uuid, "parentUuid": None, "logicalParentUuid": last, "type": "system",
            "subtype": "compact_boundary", "isSidechain": False,
            "compactMetadata": {"trigger": trigger}}


def run(objects, *args):
    """Run pseudocompact.py on a transcript: (report, summary text or None)."""
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "session.jsonl"
        source.write_text("".join(json.dumps(record) + "\n" for record in objects))
        completed = subprocess.run([sys.executable, str(SCRIPT), str(source), *args],
                                   check=True, text=True, capture_output=True)
    first, _, rest = completed.stdout.partition("\n")
    return json.loads(first), (rest or None)


def compacted(objects, summary, boundary_uuid, summary_uuid):
    """The transcript after the engine installed `summary` the way the plugin's hook hands it
    over: a boundary on the last record, then the summary as a plain user message."""
    last = objects[-1]["uuid"]
    return objects + [boundary(boundary_uuid, last),
                      turn(summary_uuid, boundary_uuid, "user", summary.rstrip("\n"))]


class SummaryTests(unittest.TestCase):
    def session(self):
        return [
            turn("u1", None, "user", "first prompt", origin={"kind": "human"}),
            turn("a1", "u1", "assistant", "first answer"),
        ]

    def test_the_summary_is_a_marker_line_a_head_and_the_records(self):
        report, summary = run(self.session())
        self.assertTrue(report["ok"])
        lines = summary.splitlines()
        self.assertTrue(lines[0].startswith(extract.MARKER))
        self.assertIn("interval 1 of 1 (user, assistant, tool-call-descr)", lines[0])
        head = json.loads(lines[1])
        self.assertEqual((head["r"], head["pseudocompact"], head["holds"]), ("head", "reingest", ["u1"]))
        self.assertIn("r says what it is", head["legend"])
        records = [json.loads(line) for line in lines[2:]]
        self.assertEqual([(r["r"], r.get("t")) for r in records],
                         [("interval", None), ("user", "first prompt"), ("asst", "first answer")])
        self.assertIn("now holds interval 1 of 1", report["message"])

    def test_a_dry_run_prints_the_report_alone(self):
        report, summary = run(self.session(), "--dry-run", "--budget", "100000")
        self.assertTrue(report["ok"] and report["dry_run"])
        self.assertIsNone(summary)
        self.assertIn("would hold", report["message"])
        self.assertIn("opened by", report["message"])

    def test_truncate_writes_only_a_notice(self):
        report, summary = run(self.session(), "--truncate")
        lines = summary.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("--truncate cleared the context", lines[0])
        self.assertEqual(json.loads(lines[1])["pseudocompact"], "truncate")

    def test_bad_options_come_back_as_a_report(self):
        report, summary = run(self.session(), "--topics", "everything")
        self.assertFalse(report["ok"])
        self.assertIn("unknown topic everything", report["message"])
        self.assertIsNone(summary)

    def test_a_second_pseudocompaction_copies_the_first(self):
        first = self.session()
        report, summary = run(first)
        after = compacted(first, summary, "B1", "P1") + [
            turn("u2", "P1", "user", "second prompt", origin={"kind": "human"}),
            turn("a2", "u2", "assistant", "second answer"),
        ]
        report, summary = run(after)
        self.assertIn("intervals 1-2 of 2", report["message"])
        self.assertIn("  copied      interval 1, from the earlier /pseudocompact summaries",
                      report["message"])
        lines = summary.splitlines()
        self.assertEqual(json.loads(lines[1])["holds"], ["u1", "B1"])
        texts = [r.get("t") for r in map(json.loads, lines[2:]) if "t" in r]
        self.assertEqual(texts, ["first prompt", "first answer", "second prompt", "second answer"])
        # Copied as records, not escaped inside one: each of the first summary's records is a
        # line of its own.
        self.assertNotIn('\\"', summary)


class CommandTests(unittest.TestCase):
    """The /pseudocompact command's words, which pseudocompact.py parses and answers alone."""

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
            for flag, _, _ in module.COMMAND_OPTIONS:
                self.assertIn(flag, report["message"])

    def test_wrong_words_are_refused_with_the_pointer_to_the_help(self):
        cases = {
            "--everything": "--everything is not an option of /pseudocompact.",
            "--truncate --topics user": "--truncate renders nothing",
            "--keep-fork-point": "--keep-fork-point goes with --agent.",
            "--last two": "--last takes a whole number, not two.",
            "--meta some": "--meta takes stub, drop or keep, not some.",
            "--topics tools": "unknown topic tools",
        }
        for words, start in cases.items():
            report, summary = self.command(words)
            self.assertEqual((report["ok"], report["kind"], summary), (False, "refused", None), words)
            self.assertIn(start, report["message"])
            self.assertTrue(report["message"].endswith("/pseudocompact --help lists the options."), words)

    def test_without_the_companion_only_a_dry_run_goes_ahead(self):
        report, summary = self.command("", answerer="no")
        self.assertEqual((report["ok"], report["kind"], summary), (False, "refused", None))
        self.assertIn("pseudocompact-compaction plugin is not loaded", report["message"])
        report, summary = self.command("--dry-run", answerer="no")
        self.assertEqual((report["ok"], report["kind"], summary), (True, "dry-run", None))

    def test_a_compact_answer_comes_with_the_summary_and_the_text_for_afterwards(self):
        report, summary = self.command("")
        self.assertEqual((report["ok"], report["kind"]), (True, "compact"))
        self.assertTrue(summary.startswith(extract.MARKER))
        self.assertTrue(report["done"].startswith("Pseudocompacted"))
        report, summary = self.command("--truncate")
        self.assertEqual(report["kind"], "compact")
        self.assertIn("--truncate cleared the context", summary)


class ChainTests(unittest.TestCase):
    """Three pseudocompactions in a row, each summary installed the way the engine stores it."""

    def chain(self):
        objects = [turn("u1", None, "user", "one", origin={"kind": "human"}),
                   turn("a1", "u1", "assistant", "answer one")]
        for k, words in ((2, "two"), (3, "three")):
            _, summary = run(objects)
            objects = compacted(objects, summary, "B%d" % (k - 1), "P%d" % (k - 1)) + [
                turn("u%d" % k, "P%d" % (k - 1), "user", words, origin={"kind": "human"}),
                turn("a%d" % k, "u%d" % k, "assistant", "answer " + words)]
        return objects

    def test_each_interval_keeps_its_own_records_after_the_copied_ones(self):
        _, summary = run(self.chain())
        owner, owned = None, {}
        for rec in map(json.loads, summary.splitlines()[2:]):
            if rec["r"] == "interval":
                owner = rec["k"]
            elif "t" in rec:
                owned.setdefault(owner, []).append(rec["t"])
        self.assertEqual(owned, {1: ["one", "answer one"], 2: ["two", "answer two"],
                                 3: ["three", "answer three"]})

    def test_rendering_every_interval_shows_each_record_once(self):
        objects = self.chain()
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
        # Each interval renders to a little over 1k tokens; half of 5000 has room for two of them.
        report, summary = run(self.session(), "--budget", "5000")
        self.assertTrue(report["ok"])
        self.assertIn("intervals 3-4 of 4", report["message"])
        self.assertIn("  left out    intervals 1-2, so that half of the room stays free",
                      report["message"])
        self.assertEqual([r["status"] for r in report["intervals"]],
                         ["left out by the size limit", "left out by the size limit",
                          "rendered", "rendered"])

    def test_narrower_topics_fit_more_intervals(self):
        report, _ = run(self.session(), "--budget", "5000", "--topics", "assistant")
        self.assertIn("intervals 1-4 of 4,", report["message"])
        self.assertIn("  topics      assistant\n", report["message"])

    def test_the_live_interval_stays_whatever_its_size(self):
        # The live interval renders to about 6.8k tokens: more than half of 9000, within all of it.
        report, _ = run(self.session(intervals=2, words=3000), "--budget", "9000")
        self.assertTrue(report["ok"])
        self.assertIn("interval 2 of 2", report["message"])
        self.assertIn("  left out    interval 1, so that half of the room stays free", report["message"])

    def test_more_than_the_budget_is_refused_with_the_last_that_fits(self):
        report, summary = run(self.session(), "--budget", "2500", "--intervals", "all")
        self.assertFalse(report["ok"])
        self.assertIsNone(summary)
        self.assertIn("  fits        --last 2, at", report["message"])
        report, _ = run(self.session(), "--budget", "2500", "--last", "2")
        self.assertTrue(report["ok"])
        self.assertIn("  left out    intervals 1-2, by --last 2", report["message"])


class WriteTests(unittest.TestCase):
    """--write appends a pseudocompaction to a transcript that is not running, in a HOME of its
    own so that the session lookups and the running-session check see only the fixture."""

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
                                   env={**__import__("os").environ, "HOME": self.home.name})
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

    def test_a_main_session_gets_a_boundary_the_summary_and_a_last_prompt(self):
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
        self.assertIn("  copied      interval 1, from the earlier /pseudocompact summaries", out)

    def test_a_running_session_is_refused(self):
        path = self.main_session()
        sessions = Path(self.home.name) / ".claude" / "sessions"
        sessions.mkdir(parents=True)
        pid = __import__("os").getpid()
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
        self.assertIn("--truncate cleared the context", summary["message"]["content"])

    def agent_file(self, name, objects):
        return self.write_file(self.project / self.SESSION / "subagents" / name, objects)

    def test_a_worker_gets_the_boundary_and_summary_with_its_fields(self):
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
        self.assertIn("  resume      SendMessage to aw1; it starts from the summary", out)

    def test_a_fork_moves_to_its_parents_newest_message_without_a_boundary(self):
        # The parent's newest response waits on a tool call, as when the parent runs this, so the
        # fork's inherited conversation ends before that response, at u3.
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
            turn("f1", None, "user", "<fork-boilerplate>\nx\n</fork-boilerplate>\n\nYour directive: go",
                 isSidechain=True, agentId="af1", sessionId=self.SESSION),
            turn("f2", "f1", "assistant", "fork work", isSidechain=True, agentId="af1",
                 sessionId=self.SESSION),
        ])
        code, out = self.run_cli(self.SESSION, "--agent", "af1")
        self.assertEqual(code, 0, out)
        ref, summary = self.records(path)[-2:]
        self.assertEqual((ref["type"], ref["parentLastUuid"]), ("fork-context-ref", "u3"))
        self.assertEqual((summary["type"], summary["parentUuid"], summary["logicalParentUuid"]),
                         ("user", None, "f2"))
        self.assertNotIn("compact_boundary", [r.get("subtype") for r in self.records(path)])
        self.assertIn("parent's conversation before this message runs to", summary["message"]["content"])
        # --keep-fork-point leaves the fork-context-ref alone.
        code, out = self.run_cli(self.SESSION, "--agent", "af1", "--keep-fork-point")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["parentLastUuid"] for r in self.records(path)
                          if r.get("type") == "fork-context-ref"], ["a1", "u3"])

    def test_a_worker_in_a_tool_call_is_refused(self):
        self.main_session()
        path = self.agent_file("agent-aw2.jsonl", [
            turn("w1", None, "user", "brief", isSidechain=True, agentId="aw2", sessionId=self.SESSION),
            {"uuid": "w2", "parentUuid": "w1", "type": "assistant", "isSidechain": True,
             "agentId": "aw2", "sessionId": self.SESSION,
             "message": {"role": "assistant", "id": "m1", "content": [
                 {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "sleep 99"}}]}},
        ])
        size = path.stat().st_size
        code, out = self.run_cli(self.SESSION, "--agent", "aw2")
        self.assertEqual(code, 1)
        self.assertIn("may still be running", out)
        self.assertEqual(path.stat().st_size, size)


if __name__ == "__main__":
    unittest.main()
