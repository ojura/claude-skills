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
        self.assertIn("INTERVALS:", report["message"])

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

    def test_a_second_pseudocompaction_carries_the_first(self):
        first = self.session()
        report, summary = run(first)
        after = compacted(first, summary, "B1", "P1") + [
            turn("u2", "P1", "user", "second prompt", origin={"kind": "human"}),
            turn("a2", "u2", "assistant", "second answer"),
        ]
        report, summary = run(after)
        self.assertIn("interval 2 of 2", report["message"])
        self.assertIn("interval 1 through the pseudocompaction summaries it carries",
                      report["message"])
        lines = summary.splitlines()
        self.assertEqual(json.loads(lines[1])["holds"], ["u1", "B1"])
        texts = [r.get("t") for r in map(json.loads, lines[2:]) if "t" in r]
        self.assertEqual(texts, ["first prompt", "first answer", "second prompt", "second answer"])
        # Carried, not escaped: the first summary's records are lines of their own.
        self.assertNotIn('\\"', summary)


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

    def test_each_interval_keeps_its_own_records_after_the_carried_ones(self):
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
        # Each interval renders to a little over 1k tokens; half of 5000 holds two of them.
        report, summary = run(self.session(), "--budget", "5000")
        self.assertTrue(report["ok"])
        self.assertIn("intervals 3-4 of 4", report["message"])
        self.assertIn("Intervals 1-2 are left out by the size limit, half of the room",
                      report["message"])
        self.assertEqual([r["status"] for r in report["intervals"]],
                         ["left out by the size limit", "left out by the size limit",
                          "rendered", "rendered"])

    def test_narrower_topics_fit_more_intervals(self):
        report, _ = run(self.session(), "--budget", "5000", "--topics", "assistant")
        self.assertIn("intervals 1-4 of 4 (assistant)", report["message"])

    def test_the_live_interval_stays_whatever_its_size(self):
        # The live interval renders to about 6.8k tokens: more than half of 9000, within all of it.
        report, _ = run(self.session(intervals=2, words=3000), "--budget", "9000")
        self.assertTrue(report["ok"])
        self.assertIn("interval 2 of 2", report["message"])
        self.assertIn("Interval 1 is left out by the size limit", report["message"])

    def test_more_than_the_budget_is_refused_with_the_last_that_fits(self):
        report, summary = run(self.session(), "--budget", "2500", "--intervals", "all")
        self.assertFalse(report["ok"])
        self.assertIsNone(summary)
        self.assertIn("--last 2 fits", report["message"])
        report, _ = run(self.session(), "--budget", "2500", "--last", "2")
        self.assertTrue(report["ok"])
        self.assertIn("Intervals 1-2 are left out by --last 2", report["message"])


if __name__ == "__main__":
    unittest.main()
