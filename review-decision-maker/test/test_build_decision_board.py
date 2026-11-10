#!/usr/bin/env python3

import base64
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_FILE = PACKAGE_ROOT / "scripts" / "build_decision_board.py"
TEMPLATE_FILE = PACKAGE_ROOT / "assets" / "decision-board-template.html"
EXAMPLE_FILE = PACKAGE_ROOT / "examples" / "findings.json"
README_FILE = PACKAGE_ROOT / "README.md"
SKILL_FILE = PACKAGE_ROOT / "SKILL.md"

spec = importlib.util.spec_from_file_location("build_decision_board", SCRIPT_FILE)
builder = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(builder)


# A 1x1 PNG image.
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def png(width, height, rgb):
    """A PNG image of one colour, made with the standard library."""
    import struct
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def embedded_data(rendered):
    match = re.search(
        r'<script id="findings-data" type="application/json">(.*?)</script>',
        rendered,
        flags=re.DOTALL,
    )
    assert match is not None
    return match.group(1)


def pdf_page():
    """A valid one-page PDF with a filled square, made with the standard library."""
    content = b"0.2 0.4 0.8 rg 20 20 160 160 re f"
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>",
               b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)


def pdfjs_directory():
    """pdf.js's build directory (pdf.min.mjs and pdf.worker.min.mjs): PDFJS_DIR, or node_modules/pdfjs-dist/build
    beside the skill or in ~/src/overleaf-workshop; None when there is none."""
    candidates = [os.environ.get("PDFJS_DIR"), PACKAGE_ROOT / "node_modules/pdfjs-dist/build",
                  Path.home() / "src/overleaf-workshop/node_modules/pdfjs-dist/build"]
    for candidate in candidates:
        if candidate and (Path(candidate) / "pdf.min.mjs").is_file() and (Path(candidate) / "pdf.worker.min.mjs").is_file():
            return Path(candidate)
    return None


class HeadlessChrome:
    """A headless Chrome with its own profile in a temporary folder, for tests of the board's behaviour.
    The test is skipped without Chrome or the websocket-client package."""

    def __init__(self, test):
        import shutil
        self.test = test
        self.binary = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        try:
            import websocket
        except ImportError:
            websocket = None
        self.websocket = websocket

    def __enter__(self):
        import os
        import subprocess
        import time
        if not self.binary or self.websocket is None:
            self.test.skipTest("needs Chrome and the websocket-client package")
        self._folder = tempfile.TemporaryDirectory()
        self.folder = Path(self._folder.name)
        profile = self.folder / "profile"
        # Keep the test browser off the desktop: no Wayland connection, the X11 platform, and never the
        # desktop's own X displays :0 and :1. A headless Chrome needs no display to run.
        env = {key: value for key, value in os.environ.items() if key != "WAYLAND_DISPLAY"}
        if env.get("DISPLAY", "").split(".")[0] in (":0", ":1"):
            del env["DISPLAY"]
        self.process = subprocess.Popen(
            [self.binary, "--headless=new", "--ozone-platform=x11", "--remote-debugging-port=0",
             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--window-size=1400,900",
             "about:blank"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        port_file = profile / "DevToolsActivePort"
        for _ in range(200):
            if port_file.exists() and port_file.read_text().strip():
                break
            time.sleep(0.05)
        self.base = f"http://127.0.0.1:{port_file.read_text().split()[0]}"
        self.tabs = []
        return self

    def __exit__(self, *exc):
        import os
        import signal
        for tab in self.tabs:
            tab.ws.close()
        os.killpg(self.process.pid, signal.SIGTERM)
        self.process.wait(timeout=20)
        self._folder.cleanup()
        return False

    def board(self, raw, pdfjs=None):
        source = self.folder / "findings.json"
        source.write_text(json.dumps(raw), encoding="utf-8")
        payload = builder.normalize_payload(raw, source, None)
        board = self.folder / "board.html"
        board.write_text(builder.render_board(payload, TEMPLATE_FILE, pdfjs), encoding="utf-8")
        return board

    def tab(self, board, before_load=None):
        tab = ChromeTab(self, board, before_load)
        self.tabs.append(tab)
        tab.wait("document.readyState === 'complete' && typeof saveTimer !== 'undefined'"
                 " && document.querySelectorAll('.finding-row').length > 0")
        return tab


class ChromeTab:
    def __init__(self, chrome, board, before_load=None):
        import urllib.request
        request = urllib.request.Request(f"{chrome.base}/json/new?about:blank", method="PUT")
        info = json.loads(urllib.request.urlopen(request).read())
        self.ws = chrome.websocket.create_connection(info["webSocketDebuggerUrl"], timeout=60, suppress_origin=True)
        self.next = 0
        if before_load:
            self.call("Page.enable")
            self.call("Page.addScriptToEvaluateOnNewDocument", {"source": before_load})
        self.call("Page.navigate", {"url": board.as_uri()})

    def call(self, method, params=None):
        self.next += 1
        self.ws.send(json.dumps({"id": self.next, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") == self.next:
                return message

    def ev(self, expression):
        message = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return message.get("result", {}).get("result", {}).get("value")

    def wait(self, expression):
        import time
        for _ in range(200):
            if self.ev(expression):
                return
            time.sleep(0.05)
        raise AssertionError(f"timed out: {expression}")

    def key(self, name, **modifiers):
        """A key press as the viewer's document-level listener receives it."""
        init = json.dumps({"key": name, "bubbles": True, "cancelable": True, **modifiers})
        self.ev(f"document.dispatchEvent(new KeyboardEvent('keydown', {init}))")

    def rule(self, finding_id, value):
        self.ev(f"document.querySelector('input[type=\"radio\"][data-finding-id={json.dumps(finding_id)}]"
                f"[value={json.dumps(value)}]').click()")
        # a hidden tab runs the 180 ms save timer up to a second late
        self.wait("saveTimer === null")


class DecisionBoardBuilderTest(unittest.TestCase):
    def test_example_builds_a_self_contained_board(self):
        raw = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
        payload = builder.normalize_payload(raw, EXAMPLE_FILE, None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)

        self.assertEqual(rendered.count('class="finding-row"'), 3)
        self.assertIn("Example branch review findings", rendered)
        self.assertIn("Critical", rendered)
        self.assertIn("src/frame_reader.cpp:<strong>42-57</strong>", rendered)
        self.assertNotRegex(rendered, builder.TOKEN_PATTERN)
        self.assertNotIn("1887", rendered)

        match = re.search(
            r'<script id="findings-data" type="application/json">(.*?)</script>',
            rendered,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match)
        embedded = json.loads(match.group(1))
        self.assertEqual(embedded["initial_decisions"], {"F002": "discuss"})
        self.assertEqual(
            embedded["initial_notes"],
            {"F002": "Confirm whether this API is public before choosing the rename scope."},
        )
        self.assertIn('value="resolved"', rendered)
        self.assertIn('data-stat-decision="resolved"', rendered)
        self.assertIn('<option value="resolved">Resolved</option>', rendered)
        self.assertEqual(embedded["decision_schema_version"], 2)

    def test_resolved_is_a_valid_seeded_decision(self):
        raw = {
            "findings": [
                {
                    "id": "F001",
                    "title": "The comment is already addressed",
                    "decision": "resolved",
                    "note": "The current test covers the reported case.",
                }
            ]
        }
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        self.assertEqual(payload["initial_decisions"], {"F001": "resolved"})
        self.assertEqual(
            payload["initial_notes"],
            {"F001": "The current test covers the reported case."},
        )
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertIn('class="decision-option decision-resolved"', rendered)
        self.assertIn("const DECISION_VALUES = ['undecided', 'resolved', 'fix', 'discuss', 'defer', 'reject'];", rendered)

    def test_unknown_decision_is_rejected(self):
        raw = {"findings": [{"id": "F001", "title": "Claim", "decision": "done"}]}
        with self.assertRaisesRegex(ValueError, "decision must be one of"):
            builder.normalize_payload(raw, Path("findings.json"), None)

    def test_html_snapshot_export_embeds_current_review_state(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn('id="export-html"', template)
        self.assertIn("document.getElementById('export-html').addEventListener('click', exportHtmlSnapshot);", template)
        self.assertIn("function exportHtmlSnapshot() {", template)
        self.assertIn("initial_decisions: Object.fromEntries", template)
        self.assertIn("initial_notes: Object.fromEntries", template)
        self.assertIn("initial_theme: state.theme", template)
        self.assertIn("initial_density: state.density", template)
        self.assertIn("embedded_snapshot_id: embeddedAt", template)
        self.assertIn("dataScript.textContent = jsonForEmbeddedScript(embeddedSnapshotData());", template)
        self.assertIn("branch-review-findings-snapshot-v1", template)
        self.assertIn("return `<!doctype html>\\n${root.outerHTML}\\n`;", template)

    def test_progress_filters_and_bottom_actions_keep_the_requested_layout(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        progress = re.search(
            r'<section class="panel progress-panel".*?</section>',
            template,
            flags=re.DOTALL,
        )
        filters = re.search(
            r'<section class="panel filter-panel".*?</section>',
            template,
            flags=re.DOTALL,
        )
        bottom_controls = re.search(
            r'<section class="panel bottom-control-panel".*?</section>',
            template,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(progress)
        self.assertIsNotNone(filters)
        self.assertIsNotNone(bottom_controls)
        self.assertLess(progress.start(), filters.start())
        self.assertLess(filters.start(), bottom_controls.start())
        self.assertLess(bottom_controls.start(), template.index('<section class="panel table-panel"'))

        self.assertIn('id="progress-track"', progress.group(0))
        self.assertIn('class="summary-stats"', progress.group(0))
        self.assertNotIn('id="search"', progress.group(0))

        self.assertIn('id="search"', filters.group(0))
        self.assertIn('id="reset-decisions"', filters.group(0))
        self.assertNotIn('id="hide-decided"', filters.group(0))

        self.assertIn('id="next-undecided"', bottom_controls.group(0))
        self.assertIn('id="hide-decided"', bottom_controls.group(0))
        self.assertNotIn('id="reset-decisions"', bottom_controls.group(0))
        self.assertIn('class="segmented-export"', bottom_controls.group(0))
        self.assertNotIn('id="export-menu"', template)
        self.assertNotIn('<details class="export-menu"', template)
        for control_id in ("export-html", "export-json", "copy-json", "export-csv"):
            self.assertEqual(template.count(f'id="{control_id}"'), 1)
            segment = re.search(
                rf'<button class="button" id="{control_id}".*?</button>',
                bottom_controls.group(0),
                flags=re.DOTALL,
            )
            self.assertIsNotNone(segment)
            self.assertIn('class="button-icon"', segment.group(0))

        self.assertRegex(template, r"\.progress-panel \{\s+position: sticky;")
        self.assertRegex(template, r"\.filter-panel \{\s+position: relative;")
        self.assertRegex(template, r"\.bottom-control-panel \{\s+position: fixed;")
        self.assertIn("top: var(--sticky-controls-offset, 0px);", template)
        self.assertIn("progressPanel.getBoundingClientRect().height", template)
        self.assertIn("bottomControlPanel.getBoundingClientRect().height", template)
        self.assertIn("progressPanelResizeObserver.observe(progressPanel)", template)
        self.assertIn("bottomControlResizeObserver.observe(bottomControlPanel)", template)
        self.assertIn("padding-bottom: var(--bottom-controls-offset, 0px);", template)
        self.assertIsNotNone(
            re.search(
                r"\.segmented-export \.button \{.*?border-radius: 0;",
                template,
                flags=re.DOTALL,
            )
        )
        self.assertIn(".segmented-export .button:first-child", template)
        self.assertIn(".segmented-export .button:last-child", template)
        self.assertNotIn("mobile-next-undecided", template)
        self.assertNotIn("mobile-show-filters", template)

    def test_responsive_progress_layout_avoids_tablet_overflow_and_short_viewport_trapping(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn(
            "@media (max-width: 1200px) {\n      .summary-stats { grid-template-columns: repeat(3, minmax(8rem, 1fr)); }",
            template,
        )
        self.assertIn(
            "@media (max-width: 600px) {\n      .summary-stats { grid-template-columns: repeat(2, minmax(8rem, 1fr)); }",
            template,
        )
        self.assertIn(
            "@media (max-height: 520px) {\n      .progress-panel { position: relative; top: auto; }",
            template,
        )

    def test_documentation_describes_sticky_behavior_and_short_height_fallback(self):
        readme = README_FILE.read_text(encoding="utf-8")
        skill = SKILL_FILE.read_text(encoding="utf-8")
        self.assertIn("progress panel sticks to the top", readme)
        self.assertIn("table header sticks immediately below", readme)
        self.assertIn("short-height or highly zoomed views", readme)
        self.assertIn("progress panel sticky at the top", skill)
        self.assertIn("table header sticky immediately below", skill)
        self.assertIn("short-height fallback", skill)
        self.assertNotIn("progress panel fixed at the top", readme)
        self.assertNotIn("progress panel fixed at the top", skill)

    def test_javascript_literal_element_ids_exist_in_the_template(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        declared_ids = set(re.findall(r'\bid="([^"]+)"', template))
        referenced_ids = set(re.findall(r"getElementById\('([^']+)'\)", template))
        # The builder adds these when it embeds pdf.js; the page works without them.
        builder_ids = {"pdfjs-module", "pdfjs-worker"}
        self.assertEqual(referenced_ids - declared_ids - builder_ids, set())
        self.assertIn('id="{element_id}"', SCRIPT_FILE.read_text(encoding="utf-8"))

    def test_resolved_is_purple_and_fix_is_green(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn("--good: #0ca30c;", template)
        self.assertIn("--purple: #7c3aed;", template)

        raw = {"findings": [{"id": "F001", "title": "Claim"}]}
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertIn(".stat-resolved .stat-mark { background: var(--purple); }", rendered)
        self.assertIn(".stat-fix .stat-mark { background: var(--good); }", rendered)
        self.assertIn(".decision-resolved { --row-choice: var(--purple); }", rendered)
        self.assertIn(".decision-fix { --row-choice: var(--good); }", rendered)
        # The rows have no coloured stripe; the chosen ruling shows in its own control.
        self.assertNotIn("--row-status", rendered)

    def test_custom_decisions_render_across_the_board(self):
        raw = {
            "decisions": [
                {"value": "wipe", "label": "Wipe completely", "slot": "red"},
                "trim:Trim",
                "merge:Merge with…",
                "keep:Keep",
                "discuss:Discuss",
            ],
            "findings": [
                {"id": "M001", "title": "Stale entry", "decision": "wipe", "note": "Superseded."},
                {"id": "M002", "title": "Long entry"},
            ],
        }
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        self.assertEqual(payload["initial_decisions"], {"M001": "wipe"})
        self.assertEqual(
            [entry["value"] for entry in payload["decisions"]],
            ["wipe", "trim", "merge", "keep", "discuss"],
        )
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertIn('class="decision-option decision-wipe"', rendered)
        self.assertIn("<span>Wipe completely</span>", rendered)
        self.assertIn('data-stat-decision="wipe"', rendered)
        self.assertIn('<option value="merge">Merge with…</option>', rendered)
        self.assertIn(
            "const DECISION_VALUES = ['undecided', 'wipe', 'trim', 'merge', 'keep', 'discuss'];",
            rendered,
        )
        self.assertIn("const DECISION_RANK = {'undecided': 0, 'wipe': 1", rendered)
        self.assertIn(".stat-wipe .stat-mark { background: var(--critical); }", rendered)
        self.assertNotIn('value="resolved"', rendered)
        self.assertNotRegex(rendered, builder.TOKEN_PATTERN)

    def test_custom_decisions_reject_reserved_duplicate_and_malformed_entries(self):
        finding = [{"id": "F001", "title": "Claim"}]
        cases = {
            "reserved": [{"value": "undecided", "label": "Undecided"}],
            "duplicate": ["keep:Keep", "keep:Keep again"],
            "bad value": ["Keep:Keep"],
            "bad slot": [{"value": "keep", "label": "Keep", "slot": "mauve"}],
            "too few": ["keep:Keep"],
        }
        for name, decisions in cases.items():
            with self.subTest(case=name):
                raw = {"decisions": decisions, "findings": finding}
                with self.assertRaises(ValueError):
                    builder.normalize_payload(raw, Path("findings.json"), None)
        with self.assertRaisesRegex(ValueError, "decision must be one of"):
            builder.normalize_payload(
                {
                    "decisions": ["keep:Keep", "wipe:Wipe"],
                    "findings": [{"id": "F001", "title": "Claim", "decision": "resolved"}],
                },
                Path("findings.json"),
                None,
            )

    def test_cli_decisions_string_overrides_the_input_field(self):
        raw = {
            "decisions": ["keep:Keep", "wipe:Wipe"],
            "findings": [{"id": "F001", "title": "Claim"}],
        }
        payload = builder.normalize_payload(
            raw, Path("findings.json"), None, "adopt:Adopt,park:Park:gray"
        )
        self.assertEqual(
            [(entry["value"], entry["label"], entry["slot"]) for entry in payload["decisions"]],
            [("adopt", "Adopt", "purple"), ("park", "Park", "gray")],
        )

    def test_script_writes_the_requested_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output_file = Path(directory) / "board.html"
            raw = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
            payload = builder.normalize_payload(raw, EXAMPLE_FILE, "Override title")
            output_file.write_text(builder.render_board(payload, TEMPLATE_FILE), encoding="utf-8")
            self.assertTrue(output_file.is_file())
            self.assertIn("Override title", output_file.read_text(encoding="utf-8"))

    def test_token_shaped_source_text_is_not_replaced(self):
        raw = {
            "title": "Review @@FINDING_COUNT@@ literally",
            "source": "@@SOURCE_NAME@@.json",
            "findings": [
                {
                    "id": "F001",
                    "title": "Keep @@BOARD_TITLE@@ in the finding",
                    "description": "The source contains @@AGENT_OPTIONS@@ as plain text.",
                }
            ],
        }
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertIn("Review @@FINDING_COUNT@@ literally", rendered)
        self.assertIn("Keep @@BOARD_TITLE@@ in the finding", rendered)
        self.assertIn("The source contains @@AGENT_OPTIONS@@ as plain text.", rendered)
        self.assertIn("@@SOURCE_NAME@@.json", rendered)

    def test_category_symbols_are_preserved_without_collisions(self):
        raw = {
            "findings": [
                {"id": "F001", "title": "C plus plus", "category": "C++"},
                {"id": "F002", "title": "C sharp", "category": "C#"},
                {"id": "F003", "title": "API", "category": "api-naming"},
            ]
        }
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertIn('<option value="C++">C++</option>', rendered)
        self.assertIn('<option value="C#">C#</option>', rendered)
        self.assertIn('<option value="api-naming">API Naming</option>', rendered)

    def test_template_token_mismatch_is_rejected(self):
        raw = {"findings": [{"id": "F001", "title": "First"}]}
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        with tempfile.TemporaryDirectory() as directory:
            broken_template = Path(directory) / "template.html"
            template_text = TEMPLATE_FILE.read_text(encoding="utf-8")
            broken_template.write_text(
                template_text.replace("@@SOURCE_NAME@@", "source", 1),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "template token mismatch"):
                builder.render_board(payload, broken_template)

    def test_present_falsy_ids_are_rejected_instead_of_replaced(self):
        for invalid_id in (0, "", None):
            with self.subTest(invalid_id=invalid_id):
                raw = {"findings": [{"id": invalid_id, "title": "Claim"}]}
                with self.assertRaisesRegex(ValueError, "id must match"):
                    builder.normalize_payload(raw, Path("findings.json"), None)

    def test_digit_bearing_unknown_template_token_is_rejected(self):
        raw = {"findings": [{"id": "F001", "title": "First"}]}
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        with tempfile.TemporaryDirectory() as directory:
            broken_template = Path(directory) / "template.html"
            broken_template.write_text(
                TEMPLATE_FILE.read_text(encoding="utf-8") + "\n@@EXTRA_TOKEN_2@@\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "unknown: @@EXTRA_TOKEN_2@@"):
                builder.render_board(payload, broken_template)

    def test_duplicate_ids_are_rejected(self):
        raw = {
            "findings": [
                {"id": "F001", "title": "First"},
                {"id": "F001", "title": "Second"},
            ]
        }
        with self.assertRaisesRegex(ValueError, "duplicate finding id F001"):
            builder.normalize_payload(raw, Path("findings.json"), None)

    def test_csv_cells_are_quoted_with_inner_quotes_doubled(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        csv_function = re.search(
            r"function csvCell\(value\) \{.*?\n    \}",
            template,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(csv_function)
        self.assertIn("""`"${String(value ?? '').replaceAll('"', '""')}"`""", csv_function.group(0))

    def test_import_undo_is_invalidated_by_manual_edits(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        decision_handler = re.search(
            r"document\.addEventListener\('change'.*?\n    \}\);",
            template,
            flags=re.DOTALL,
        )
        note_handler = re.search(
            r"document\.addEventListener\('input'.*?\n    \}\);",
            template,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(decision_handler)
        self.assertIsNotNone(note_handler)
        self.assertIn("invalidateImportRollback();", decision_handler.group(0))
        self.assertIn("invalidateImportRollback();", note_handler.group(0))

    def test_import_missing_count_tracks_presence_not_validity(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn(
            "if (FINDING_BY_ID.has(candidate.id)) presentFindingIds.add(candidate.id);",
            template,
        )
        self.assertIn(
            "missingCount: FINDINGS.filter((finding) => !presentFindingIds.has(finding.id)).length",
            template,
        )
        self.assertNotIn("missingCount: FINDINGS.length - entries.length", template)

    def test_script_end_tag_in_finding_text_stays_inside_the_json(self):
        title = "Inline </script> in index.html ends the bootstrap block early"
        raw = {"findings": [{"id": "F001", "title": title}]}
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        embedded_match = re.search(
            r'<script id="findings-data" type="application/json">(.*?)</script>',
            rendered,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(embedded_match)
        self.assertNotIn("</script>", embedded_match.group(1))
        self.assertEqual(json.loads(embedded_match.group(1))["findings"][0]["title"], title)


    def test_figures_are_embedded_beside_the_finding(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "shots").mkdir()
            (folder / "shots" / "page.png").write_bytes(PNG_1X1)
            raw = {
                "findings": [
                    {
                        "id": "F001",
                        "title": "Gap between boxes",
                        "figures": [{"path": "shots/page.png", "caption": "Page 12 <before> & after"}],
                    }
                ]
            }
            payload = builder.normalize_payload(raw, folder / "findings.json", None)
            rendered = builder.render_board(payload, TEMPLATE_FILE)

        self.assertIn('class="figure-strip"', rendered)
        self.assertIn('<img src="data:image/png;base64,', rendered)
        self.assertIn("<figcaption>Page 12 &lt;before&gt; &amp; after</figcaption>", rendered)
        self.assertIn('alt="Page 12 &lt;before&gt; &amp; after"', rendered)
        embedded_text = embedded_data(rendered)
        embedded = json.loads(embedded_text)
        figure = embedded["findings"][0]["figures"][0]
        self.assertEqual(figure["media_type"], "image/png")
        self.assertEqual(figure["caption"], "Page 12 <before> & after")
        self.assertEqual(len(figure["sha256"]), 64)
        # The image is in the row only; the JSON that search and export use stays small.
        self.assertNotIn("figure_data", embedded)
        self.assertNotIn(base64.b64encode(PNG_1X1).decode("ascii")[:24], embedded_text)

    def test_a_changed_image_gives_a_new_dataset_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            image = folder / "page.png"
            raw = {"findings": [{"id": "F001", "title": "T", "figures": ["page.png"]}]}
            image.write_bytes(PNG_1X1)
            first = builder.normalize_payload(raw, folder / "findings.json", None)["dataset_signature"]
            again = builder.normalize_payload(raw, folder / "findings.json", None)["dataset_signature"]
            image.write_bytes(PNG_1X1 + b"\0")
            changed = builder.normalize_payload(raw, folder / "findings.json", None)["dataset_signature"]
        self.assertEqual(first, again)
        self.assertNotEqual(first, changed)

    def test_svg_figures_are_embedded(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "diagram.svg").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!-- Created with Inkscape -->\n'
                '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
                '<rect width="10" height="10"/></svg>\n',
                encoding="utf-8",
            )
            raw = {"findings": [{"id": "F001", "title": "T", "figures": ["diagram.svg"]}]}
            payload = builder.normalize_payload(raw, folder / "findings.json", None)
            rendered = builder.render_board(payload, TEMPLATE_FILE)

        self.assertIn('<img src="data:image/svg+xml;base64,', rendered)
        figure = json.loads(embedded_data(rendered))["findings"][0]["figures"][0]
        self.assertEqual(figure["media_type"], "image/svg+xml")

    def test_figures_reject_non_images_unreadable_files_and_missing_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "notes.txt").write_text("Page 12 has a wide gap.\n", encoding="utf-8")
            for figure in ({"path": "notes.txt"}, {"path": "absent.png"}, {"caption": "no path"}, 7):
                with self.subTest(figure=figure):
                    raw = {"findings": [{"id": "F001", "title": "T", "figures": [figure]}]}
                    with self.assertRaises(ValueError):
                        builder.normalize_payload(raw, folder / "findings.json", None)

    def test_findings_without_figures_render_no_strip(self):
        raw = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
        payload = builder.normalize_payload(raw, EXAMPLE_FILE, None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)
        self.assertNotIn('class="figure-strip"', rendered)
        self.assertNotIn('"figures"', embedded_data(rendered))
        self.assertIn('id="figure-dialog"', rendered)


    OPTION_DECISIONS = ["current:CURRENT", "a:A", "b:B", "discuss:Discuss"]

    def test_options_are_shown_and_limit_the_offered_decisions(self):
        raw = {
            "decisions": self.OPTION_DECISIONS,
            "findings": [
                {
                    "id": "F001",
                    "title": "Gap between boxes",
                    "options": [
                        {"value": "current", "text": "One gap <for> all & every box"},
                        {"value": "a", "text": "A larger gap"},
                    ],
                },
                {
                    "id": "F002",
                    "title": "Line spacing",
                    "options": [
                        {"value": "current", "text": "14.5 pt"},
                        {"value": "a", "text": "12 pt"},
                        {"value": "b", "label": "B (pravopis)", "text": "12 pt in the lists only"},
                    ],
                },
                {"id": "F003", "title": "A finding without options"},
            ],
        }
        payload = builder.normalize_payload(raw, Path("findings.json"), None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)

        self.assertIn('<dl class="option-list" aria-label="Choices">', rendered)
        self.assertIn("<dt>CURRENT</dt><dd>One gap &lt;for&gt; all &amp; every box</dd>", rendered)
        self.assertIn("<dt>B (pravopis)</dt><dd>12 pt in the lists only</dd>", rendered)

        def offered(finding_id):
            row = re.search(rf'<tr class="finding-row" id="finding-{finding_id}".*?</tr>', rendered, flags=re.DOTALL)
            return re.findall(rf'name="decision-{finding_id}" value="([a-z]+)"', row.group(0))

        # F001 has no option b, so it does not offer b; Discuss is not an option anywhere.
        self.assertEqual(offered("F001"), ["undecided", "current", "a", "discuss"])
        self.assertEqual(offered("F002"), ["undecided", "current", "a", "b", "discuss"])
        # A finding without options offers every decision.
        self.assertEqual(offered("F003"), ["undecided", "current", "a", "b", "discuss"])
        embedded = json.loads(embedded_data(rendered))
        self.assertEqual(embedded["option_values"], ["a", "b", "current"])
        self.assertEqual(embedded["findings"][1]["options"][2]["label"], "B (pravopis)")

    def test_options_reject_unknown_duplicate_empty_and_unoffered_decisions(self):
        bad = [
            [{"value": "z", "text": "not a decision of the board"}],
            [{"value": "a", "text": "x"}, {"value": "a", "text": "y"}],
            [{"value": "a", "text": "  "}],
            [{"value": "undecided", "text": "x"}],
        ]
        for options in bad:
            with self.subTest(options=options):
                raw = {"decisions": self.OPTION_DECISIONS,
                       "findings": [{"id": "F001", "title": "T", "options": options}]}
                with self.assertRaises(ValueError):
                    builder.normalize_payload(raw, Path("findings.json"), None)
        raw = {
            "decisions": self.OPTION_DECISIONS,
            "findings": [
                {"id": "F001", "title": "T", "options": [{"value": "current", "text": "x"}, {"value": "a", "text": "y"}]},
                {"id": "F002", "title": "U", "options": [{"value": "current", "text": "x"}, {"value": "b", "text": "z"}]},
                {"id": "F003", "title": "V", "decision": "b",
                 "options": [{"value": "current", "text": "x"}, {"value": "a", "text": "y"}]},
            ],
        }
        with self.assertRaises(ValueError):
            builder.normalize_payload(raw, Path("findings.json"), None)

    def test_template_keeps_each_finding_to_its_own_options(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn("const OPTION_VALUES = new Set(DATA.option_values || []);", template)
        self.assertIn("return finding && offersDecision(finding, value) ? value : 'undecided';", template)
        self.assertIn("!offersDecision(FINDING_BY_ID.get(candidate.id), candidate.decision)", template)
        self.assertIn("decision_text: chosenOptionText(finding),", template)
        self.assertIn("'decision', 'note', 'decision_text']", template)
        self.assertIn("markChosenOption(rowById.get(id), radio.value);", template)


    def write_pdf(self, folder, name="figures.pdf"):
        path = Path(folder) / name
        path.write_bytes(b"%PDF-1.7\n% test\n")
        return path

    def test_aids_are_drawn_from_numbers_and_can_be_hidden(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "page.png").write_bytes(PNG_1X1)
            raw = {"findings": [{"id": "F001", "title": "T", "figures": [{
                "path": "page.png",
                "aids": {"width": 100, "height": 50, "rects": [[1, 2, 30, 40]], "lines": [[0, 100, 25]]},
            }]}]}
            rendered = builder.render_board(builder.normalize_payload(raw, folder / "findings.json", None), TEMPLATE_FILE)
        self.assertIn('<svg class="aid-layer" viewBox="0 0 100.0 50.0"', rendered)
        self.assertIn('<rect x="1.0" y="2.0" width="29.0" height="38.0"/>', rendered)
        self.assertIn('<line class="aid-guide" x1="0.0" y1="25.0" x2="100.0" y2="25.0"/>', rendered)
        self.assertIn('id="aids-toggle"', rendered)
        self.assertIn('body[data-aids="off"] .aid-layer { display: none; }', rendered)
        for bad in ({"width": 1, "height": 1, "rects": [["<script>", 0, 1, 1]]},
                    {"width": 1, "height": 1, "lines": [[0, 1]]}, {"width": 0, "height": 1}):
            with self.subTest(aids=bad):
                raw = {"findings": [{"id": "F001", "title": "T", "figures": [{"path": "page.png", "aids": bad}]}]}
                with tempfile.TemporaryDirectory() as directory:
                    (Path(directory) / "page.png").write_bytes(PNG_1X1)
                    with self.assertRaises(ValueError):
                        builder.normalize_payload(raw, Path(directory) / "findings.json", None)

    def test_vector_files_are_embedded_once_with_their_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "page.png").write_bytes(PNG_1X1)
            self.write_pdf(folder)
            pdfjs = folder / "pdfjs"
            pdfjs.mkdir()
            (pdfjs / "pdf.min.mjs").write_text("export const x = 1;", encoding="utf-8")
            (pdfjs / "pdf.worker.min.mjs").write_text("// worker", encoding="utf-8")
            vector = {"path": "figures.pdf", "page": 1, "plain_page": 2}
            raw = {"findings": [
                {"id": "F001", "title": "T", "figures": [{"path": "page.png", "vector": vector,
                    "variants": [{"label": "CURRENT", "vector": {"path": "figures.pdf", "page": 3}},
                                 {"label": "A", "vector": {"path": "figures.pdf", "page": 4, "plain_page": 5}}]}]},
                {"id": "F002", "title": "U", "figures": [{"path": "page.png", "vector": vector}]},
            ]}
            payload = builder.normalize_payload(raw, folder / "findings.json", None)
            rendered = builder.render_board(payload, TEMPLATE_FILE, pdfjs)
        self.assertEqual(rendered.count('<script type="application/octet-stream" id="vector-file-'), 1)
        self.assertIn('id="pdfjs-module"', rendered)
        self.assertIn('id="pdfjs-worker"', rendered)
        embedded = json.loads(embedded_data(rendered))
        figure = embedded["findings"][0]["figures"][0]
        self.assertEqual(figure["vector"], {"file": 0, "page": 1, "plain_page": 2})
        self.assertEqual([v["label"] for v in figure["variants"]], ["CURRENT", "A"])
        self.assertEqual(figure["variants"][0]["vector"], {"file": 0, "page": 3, "plain_page": 3})
        self.assertNotIn(str(folder), embedded_data(rendered))
        self.assertIn('data-finding-id="F001" data-figure-index="0"', rendered)

    def test_vector_input_is_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "page.png").write_bytes(PNG_1X1)
            (folder / "not.pdf").write_text("plain text", encoding="utf-8")
            self.write_pdf(folder)
            for vector in ({"path": "not.pdf", "page": 1}, {"path": "figures.pdf", "page": 0},
                           {"path": "figures.pdf", "page": "1"}, {"page": 1}):
                with self.subTest(vector=vector):
                    raw = {"findings": [{"id": "F001", "title": "T", "figures": [{"path": "page.png", "vector": vector}]}]}
                    with self.assertRaises(ValueError):
                        builder.normalize_payload(raw, folder / "findings.json", None)

    def test_main_script_is_not_ended_early_by_a_closing_tag_in_its_own_text(self):
        # The HTML parser ends a script element at the first "</script", even inside a JavaScript
        # comment or string. Everything after it, such as the start-up calls at the end of the
        # script, would never run. Python's parser treats script content the same way.
        raw = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
        payload = builder.normalize_payload(raw, EXAMPLE_FILE, None)
        rendered = builder.render_board(payload, TEMPLATE_FILE)

        class Scripts(HTMLParser):
            def __init__(self):
                super().__init__()
                self.scripts, self.current = [], None

            def handle_starttag(self, tag, attrs):
                if tag == "script":
                    self.current = [dict(attrs), ""]

            def handle_data(self, data):
                if self.current is not None:
                    self.current[1] += data

            def handle_endtag(self, tag):
                if tag == "script" and self.current is not None:
                    self.scripts.append(self.current)
                    self.current = None

        parser = Scripts()
        parser.feed(rendered)
        main = [data for attrs, data in parser.scripts if not attrs]
        self.assertEqual(len(main), 1)
        self.assertIn("loadState();", main[0])
        self.assertIn("refreshAll();", main[0])

    def test_viewer_keys_work_wherever_the_focus_is(self):
        # A click on the picture leaves the focus on the page body, outside the dialog, so a key
        # listener on the dialog would not hear the arrow keys. The listener is on the document and
        # acts only while the viewer is open.
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertNotIn("figureDialog.addEventListener('keydown'", template)
        self.assertRegex(
            template,
            r"document\.addEventListener\('keydown', \(event\) => \{\s*if \(!figureDialog\.open\) return;",
        )

    def test_template_viewer_uses_pdfjs_arrow_keys_and_the_aids_switch(self):
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
        self.assertIn("ArrowLeft: () => stepViewer(-1), ArrowRight: () => stepViewer(1),", template)
        self.assertIn("library.GlobalWorkerOptions.workerSrc", template)
        self.assertIn("drawPdfPage(pdf, state.aids ? vector.page : vector.plain_page, token, rezoom)", template)
        self.assertIn("aids: DATA.initial_aids !== false", template)
        self.assertIn("initial_aids: state.aids,", template)

    def test_two_tabs_of_a_board_keep_each_others_rulings(self):
        # Each tab saved its whole state, so a ruling made in one tab was lost when the other tab saved
        # next. A save now re-reads the stored state and writes only what this tab changed, and a tab takes
        # over another tab's saves through the browser's storage event. Runs in a headless Chrome.
        with HeadlessChrome(self) as chrome:
            board = chrome.board(json.loads(EXAMPLE_FILE.read_text(encoding="utf-8")))
            first, second = chrome.tab(board), chrome.tab(board)
            choices = second.ev("""JSON.stringify([...document.querySelectorAll('.finding-row')].slice(0, 3).map((row) =>
                [row.dataset.findingId, [...row.querySelectorAll('input[type="radio"]')].map((input) => input.value)
                  .find((value) => value !== 'undecided' && value !== row.dataset.decision)]))""")
            (a, va), (b, vb), (c, vc) = json.loads(choices)
            first.rule(a, va)
            second.rule(b, vb)
            first.rule(c, vc)
            stored = json.loads(first.ev("localStorage.getItem(STORAGE_KEY)"))["decisions"]
            self.assertEqual((stored.get(a), stored.get(b), stored.get(c)), (va, vb, vc))
            second.wait(f"state.decisions[{json.dumps(c)}] === {json.dumps(vc)}")

    def test_a_ruling_leaves_the_rows_in_place_when_their_order_stays(self):
        # Sorting appended every row again after each ruling, even when the order stayed the same, and the
        # browser then laid out the whole table again: on a board with 198 rows and pictures, about 85 ms
        # before the next frame. Rows now move only when the sort order changes.
        with HeadlessChrome(self) as chrome:
            tab = chrome.tab(chrome.board(json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))))
            tab.ev("""(() => { window.__moves = 0; new MutationObserver((records) => { window.__moves += records.length; })
                .observe(document.getElementById('findings-body'), {childList: true}); return 1; })()""")
            row = tab.ev("""JSON.stringify((() => { const row = document.querySelector('.finding-row');
                return [row.dataset.findingId, [...row.querySelectorAll('input[type="radio"]')].map((input) => input.value)
                  .find((value) => value !== 'undecided' && value !== row.dataset.decision)]; })())""")
            finding_id, value = json.loads(row)
            sort = tab.ev("controls.sort.value")
            tab.rule(finding_id, value)
            self.assertNotEqual(sort, "decision")
            self.assertEqual(tab.ev("window.__moves"), 0)

    def test_pdfjs_reads_figures_in_a_worker_thread_when_the_board_is_opened_from_a_file(self):
        # A board opened from a file has an opaque origin, where a module worker does not start from a blob: URL.
        # pdf.js then ran its worker's code on the page's own thread ("Setting up fake worker."), and every page
        # it read or drew blocked the page meanwhile. The worker now starts from a data: URL. pdf.js's fallback
        # loads the worker module into the page, which defines window.pdfjsWorker; a real worker does not.
        pdfjs = pdfjs_directory()
        if pdfjs is None:
            self.skipTest("needs pdf.js's build directory (set PDFJS_DIR)")
        with HeadlessChrome(self) as chrome:
            (chrome.folder / "page.png").write_bytes(PNG_1X1)
            (chrome.folder / "figures.pdf").write_bytes(pdf_page())
            raw = {"findings": [{"id": "F001", "title": "T", "figures": [{"path": "page.png",
                                                                          "vector": {"path": "figures.pdf", "page": 1}}]}]}
            tab = chrome.tab(chrome.board(raw, pdfjs), before_load="""
                window.__messages = [];
                for (const name of ['log', 'warn', 'info']) {
                  const original = console[name];
                  console[name] = function (...args) { window.__messages.push(args.map(String).join(' ')); return original.apply(this, args); };
                }""")
            tab.ev("document.querySelector('.figure-open').click()")
            tab.wait("!document.getElementById('viewer-canvas').hidden && document.getElementById('viewer-canvas').width > 0")
            self.assertFalse(tab.ev("typeof window.pdfjsWorker !== 'undefined'"))
            self.assertEqual([m for m in tab.ev("window.__messages") if "fake worker" in m.lower()], [])



SCRIPTS_DIR = PACKAGE_ROOT / "scripts"
OPTION_DECISIONS = [
    {"value": "current", "label": "CURRENT"},
    {"value": "a", "label": "A", "show_total": False},
    {"value": "b", "label": "B", "show_total": False},
    {"value": "discuss", "label": "Discuss"},
    {"value": "defer", "label": "Defer"},
]


def variant_board(folder, board_id=None, f001_options=("current", "a", "b"), f003_title="Margins"):
    """Findings with figures whose variants are pictures beside the board, each standing for a ruling.
    F002 has no figures, so the viewer's item keys pass over it."""
    pictures = folder / "p"
    pictures.mkdir(exist_ok=True)
    for name, colour in (("current", (200, 40, 40)), ("a", (40, 160, 40)), ("b", (40, 40, 200)), ("ref", (120, 120, 120))):
        (pictures / f"{name}.png").write_bytes(png(40, 30, colour))
    (folder / "page.png").write_bytes(png(40, 30, (255, 255, 255)))

    def figure(caption):
        return {"path": "page.png", "caption": caption, "variants": [
            {"label": "CURRENT", "raster": "p/current.png", "rulings": ["current"], "caption": f"{caption}: as it is"},
            {"label": "A", "raster": "p/a.png", "option": "a"},
            {"label": "B", "raster": "p/b.png", "rulings": "b"},
            {"label": "Reference", "raster": "p/ref.png"},
        ]}

    texts = {"current": "Keep the gap", "a": "Add 12 pt", "b": "Remove the gap"}
    raw = {
        "decisions": OPTION_DECISIONS,
        "findings": [
            {"id": "F001", "title": "Spacing", "options": [{"value": v, "text": texts[v]} for v in f001_options],
             "figures": [figure("Page 3"), figure("Page 4")]},
            {"id": "F002", "title": "Wording", "options": [{"value": "current", "text": "Keep"}]},
            {"id": "F003", "title": f003_title, "options": [{"value": "current", "text": "Keep"}, {"value": "a", "text": "Wider"}],
             "figures": [figure("Page 9")]},
        ],
    }
    if board_id:
        raw["board_id"] = board_id
    return raw


class FigureVariantBuilderTest(unittest.TestCase):
    def test_variants_kept_beside_the_board_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            raw = variant_board(folder)
            payload = builder.normalize_payload(raw, folder / "findings.json", None)
            variants = payload["findings"][0]["figures"][0]["variants"]
            self.assertEqual([v.get("rulings") for v in variants], [["current"], ["a"], ["b"], None])
            self.assertEqual(variants[0], {"label": "CURRENT", "raster": "p/current.png", "vector": None,
                                           "rulings": ["current"], "caption": "Page 3: as it is"})
            self.assertEqual(builder.board_relative_files(payload)[:2], ["p/current.png", "p/a.png"])
            (folder / "p" / "page.pdf").write_bytes(pdf_page())
            (folder / "p" / "page.pdf.js").write_text("x", encoding="ascii")
            (folder / "p" / "notes.txt").write_text("not a picture", encoding="utf-8")
            bad = [
                {"raster": str(folder / "p" / "a.png")},
                {"raster": "../p/a.png"},
                {"raster": "p/missing.png"},
                {"raster": "p/notes.txt"},
                {"raster": "p/a.png", "pdf_script": "p/missing.pdf.js"},
                {"raster": "p/a.png", "pdf_script": "p/page.pdf.js", "page": 0},
                {"raster": "p/a.png", "pdf_script": "p/page.pdf.js", "page": "1"},
                {"raster": "p/a.png", "rulings": ["keep"]},
                {"raster": "p/a.png", "rulings": ["undecided"]},
                {"raster": "p/a.png", "rulings": [""]},
                {"raster": "p/a.png", "caption": 3},
            ]
            for variant in bad:
                with self.subTest(variant=variant):
                    broken = variant_board(folder)
                    broken["findings"][0]["figures"][0]["variants"][1] = {"label": "A", **variant}
                    with self.assertRaises(ValueError):
                        builder.normalize_payload(broken, folder / "findings.json", None)
            good = variant_board(folder)
            good["findings"][0]["figures"][0]["variants"][1] = {"label": "A", "raster": "p/a.png",
                                                                 "pdf_script": "p/page.pdf.js", "page": 1}
            entry = builder.normalize_payload(good, folder / "findings.json", None)["findings"][0]["figures"][0]["variants"][1]
            self.assertEqual((entry["pdf_script"], entry["page"], entry["pdf_bytes"]), ("p/page.pdf.js", 1, 1))

    def test_pdfjs_is_embedded_for_a_board_whose_only_pages_are_pdf_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            raw = variant_board(folder)
            (folder / "p" / "page.pdf.js").write_text("x", encoding="ascii")
            raw["findings"][0]["figures"][0]["variants"][1]["pdf_script"] = "p/page.pdf.js"
            pdfjs = folder / "pdfjs"
            pdfjs.mkdir()
            for name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
                (pdfjs / name).write_text("// stand-in", encoding="utf-8")
            payload = builder.normalize_payload(raw, folder / "findings.json", None)
            self.assertEqual(payload["vector_files"], [])
            rendered = builder.render_board(payload, TEMPLATE_FILE, pdfjs)
            self.assertIn('id="pdfjs-module"', rendered)
            self.assertIn('id="pdfjs-worker"', rendered)

    def test_the_builder_refuses_to_write_a_board_away_from_its_pictures(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "findings.json"
            source.write_text(json.dumps(variant_board(folder)), encoding="utf-8")
            (folder / "elsewhere").mkdir()
            command = [sys.executable, "-B", str(SCRIPT_FILE), str(source)]
            refused = subprocess.run(command + [str(folder / "elsewhere" / "board.html")], capture_output=True, text=True)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("write it into", refused.stderr)
            written = subprocess.run(command + [str(folder / "board.html")], capture_output=True, text=True)
            self.assertEqual(written.returncode, 0, written.stderr)

    def test_decisions_that_name_each_findings_own_option_leave_the_progress_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            payload = builder.normalize_payload(variant_board(folder), folder / "findings.json", None)
            rendered = builder.render_board(payload, TEMPLATE_FILE)
            buttons = dict(re.findall(r'<button class="stat-button stat-([a-z-]+)" type="button" data-stat-decision="[a-z-]+" aria-pressed="false"( hidden)?>', rendered))
            self.assertEqual(buttons, {"undecided": "", "current": "", "a": " hidden", "b": " hidden", "discuss": "", "defer": ""})
            with self.assertRaises(ValueError):
                builder.normalize_decisions([{"value": "a", "label": "A", "show_total": "no"}, "b:B"])

    def test_a_board_can_hold_many_option_decisions_with_repeating_colours(self):
        letters = [f"{chr(ord('a') + n)}:{chr(ord('A') + n)}" for n in range(12)]
        decisions = builder.normalize_decisions(",".join(letters + ["keep:Keep", "discuss:Discuss"]))
        self.assertEqual(len(decisions), 14)
        slots = [decision["slot"] for decision in decisions]
        self.assertEqual(slots[:7], list(builder.DEFAULT_SLOT_ORDER))
        self.assertEqual(slots[7:], list(builder.DEFAULT_SLOT_ORDER))
        with self.assertRaises(ValueError):
            builder.normalize_decisions(",".join(f"d{n}:D{n}" for n in range(41)))

    def test_board_id_must_be_a_name(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            payload = builder.normalize_payload(variant_board(folder, board_id=" book "), folder / "findings.json", None)
            self.assertEqual(payload["board_id"], "book")
            unnamed = builder.normalize_payload(variant_board(folder), folder / "findings.json", None)
            self.assertIsNone(unnamed["board_id"])
            # the name is not part of the dataset signature
            self.assertEqual(payload["dataset_signature"], unnamed["dataset_signature"])
            for value in ("", "  ", 3):
                with self.subTest(board_id=value):
                    raw = variant_board(folder)
                    raw["board_id"] = value
                    with self.assertRaises(ValueError):
                        builder.normalize_payload(raw, folder / "findings.json", None)

    def test_pdf_script_writes_a_pdf_the_board_can_load_from_a_file(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "page.pdf").write_bytes(pdf_page())
            (folder / "notes.txt").write_text("text", encoding="utf-8")
            done = subprocess.run([sys.executable, "-B", str(SCRIPTS_DIR / "pdf_script.py"), str(folder / "page.pdf")],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            script = (folder / "page.pdf.js").read_text(encoding="ascii")
            match = re.fullmatch(r'\(window\.__boardPdf = window\.__boardPdf \|\| \{\}\)'
                                 r'\[document\.currentScript\.getAttribute\("src"\)\] = "([A-Za-z0-9+/=]+)";\n', script)
            self.assertIsNotNone(match)
            self.assertEqual(base64.b64decode(match.group(1)), pdf_page())
            refused = subprocess.run([sys.executable, "-B", str(SCRIPTS_DIR / "pdf_script.py"), str(folder / "notes.txt")],
                                     capture_output=True, text=True)
            self.assertEqual(refused.returncode, 1)


class FigureViewerTest(unittest.TestCase):
    """The enlarged view's rulings dock, keys, zoom and loading, in a headless Chrome."""

    def open_viewer(self, tab, finding_id, figure_index=0):
        tab.ev(f"document.querySelector('.figure-open[data-finding-id=\"{finding_id}\"][data-figure-index=\"{figure_index}\"]').click()")
        tab.wait(f"figureDialog.open && viewer.findingId === {json.dumps(finding_id)} && viewer.figureIndex === {figure_index}"
                 " && !viewerCanvas.hidden && viewerCanvas.width > 0")

    def where(self, tab):
        return json.loads(tab.ev("JSON.stringify([viewer.findingId, viewer.figureIndex, viewer.index])"))

    def test_the_dock_and_the_keys_set_rulings_and_move_through_variants_figures_and_findings(self):
        with HeadlessChrome(self) as chrome:
            tab = chrome.tab(chrome.board(variant_board(chrome.folder)))
            # Undecided: the first variant that stands for a ruling.
            self.open_viewer(tab, "F001")
            self.assertEqual(self.where(tab), ["F001", 0, 0])
            self.assertEqual(tab.ev("document.getElementById('figure-dialog-caption').textContent"), "Page 3: as it is")
            self.assertIn("Spacing", tab.ev("document.getElementById('viewer-finding').textContent"))
            dock = json.loads(tab.ev("JSON.stringify([...document.querySelectorAll('#dock-choices .dock-choice')].map((b) => b.dataset.value))"))
            self.assertEqual(dock, ["undecided", "current", "a", "b", "discuss", "defer"])
            self.assertEqual(tab.ev("document.querySelector('.dock-choice[data-value=\"a\"]').textContent"), "AAdd 12 pt")
            self.assertEqual(tab.ev("document.querySelector('.dock-choice[data-value=\"current\"]').dataset.shown"), "true")

            # A click in the dock rules the finding and shows the variant that stands for the ruling, framed.
            tab.ev("document.querySelector('.dock-choice[data-value=\"a\"]').click()")
            tab.wait("saveTimer === null")
            self.assertEqual(tab.ev("state.decisions.F001"), "a")
            self.assertEqual(tab.ev("document.querySelector('input[name=\"decision-F001\"]:checked').value"), "a")
            tab.wait("viewer.index === 1 && viewerCanvas.classList.contains('picked') && viewerCanvas.classList.contains('decision-a')")
            self.assertEqual(tab.ev("document.querySelector('.dock-choice[aria-pressed=\"true\"]').dataset.value"), "a")

            # S and W: the next and previous ruling.
            tab.key("s")
            tab.wait("state.decisions.F001 === 'b'")
            tab.key("W")
            tab.wait("state.decisions.F001 === 'a'")

            # Right arrow to B, then Space rules B; on the reference, Space leaves the ruling alone.
            tab.key("ArrowRight")
            tab.wait("viewer.index === 2")
            self.assertFalse(tab.ev("viewerCanvas.classList.contains('picked')"))
            tab.key(" ")
            tab.wait("state.decisions.F001 === 'b' && viewerCanvas.classList.contains('picked')")
            tab.key("ArrowRight")
            tab.wait("viewer.index === 3")
            tab.key(" ")
            self.assertEqual(tab.ev("state.decisions.F001"), "b")

            # Keys typed into the dock's note stay in the note.
            tab.ev("document.getElementById('dock-note').focus()")
            tab.ev("document.getElementById('dock-note').dispatchEvent(new KeyboardEvent('keydown', {key: 's', bubbles: true}))")
            self.assertEqual(tab.ev("state.decisions.F001"), "b")
            tab.ev("(() => { const note = document.getElementById('dock-note'); note.value = 'B reads best';"
                   " note.dispatchEvent(new Event('input', {bubbles: true})); note.blur(); })()")
            tab.wait("saveTimer === null")
            self.assertEqual(tab.ev("state.notes.F001"), "B reads best")
            self.assertEqual(tab.ev("document.querySelector('textarea[data-note-id=\"F001\"]').value"), "B reads best")

            # Down: the next figure at the variant with the same label; past the last figure, the next finding
            # with figures (F002 has none), at its ruling's variant. Page Up: the previous finding's first figure.
            tab.key("ArrowDown")
            tab.wait("viewer.figureIndex === 1")
            self.assertEqual(self.where(tab), ["F001", 1, 3])
            self.assertIn("figure2/ 2", tab.ev("document.getElementById('viewer-finding').textContent"))
            tab.key("ArrowDown")
            tab.wait("viewer.findingId === 'F003'")
            self.assertEqual(self.where(tab), ["F003", 0, 0])
            tab.key("ArrowUp")
            tab.wait("viewer.findingId === 'F001'")
            self.assertEqual(self.where(tab)[:2], ["F001", 1])
            tab.key("PageDown")
            tab.wait("viewer.findingId === 'F003'")
            tab.key("PageUp")
            tab.wait("viewer.findingId === 'F001'")
            self.assertEqual(self.where(tab), ["F001", 0, 2])

            # D hides and shows the dock, and the board remembers it.
            self.assertEqual(tab.ev("viewerDock.dataset.collapsed"), "false")
            tab.key("d")
            self.assertEqual(tab.ev("viewerDock.dataset.collapsed"), "true")
            self.assertEqual(tab.ev("localStorage.getItem('decision-board-dock-collapsed')"), "true")
            tab.key("D")
            self.assertEqual(tab.ev("viewerDock.dataset.collapsed"), "false")

    def test_the_wheel_zooms_by_ten_percent_a_notch_and_a_pinch_by_the_fingers(self):
        # A notch of this device is measured from wheelDeltaY (120 a notch) on events big enough for it to be
        # exact; a touchpad's small events are fractions of a notch. Ctrl makes it four times finer. A pinch
        # arrives with ctrlKey set but without the Ctrl key held.
        with HeadlessChrome(self) as chrome:
            tab = chrome.tab(chrome.board(variant_board(chrome.folder)))
            self.open_viewer(tab, "F001")

            def wheel(delta_y, wheel_delta_y, ctrl=False):
                init = json.dumps({"deltaY": delta_y, "wheelDeltaY": wheel_delta_y, "deltaMode": 0, "ctrlKey": ctrl,
                                   "bubbles": True, "cancelable": True})
                return tab.ev(f"""(() => {{ const box = viewerStage.getBoundingClientRect();
                    const event = new WheelEvent('wheel', {{...{init}, clientX: box.left + box.width / 2, clientY: box.top + box.height / 2}});
                    viewerStage.dispatchEvent(event); return [event.defaultPrevented, viewer.zoom]; }})()""")

            prevented, zoom = wheel(53.3, -120)
            self.assertTrue(prevented)
            self.assertAlmostEqual(zoom, 1 / 1.1, places=6)
            _, zoom = wheel(-53.3, 120)
            self.assertAlmostEqual(zoom, 1.0, places=6)
            _, zoom = wheel(-5.33, 12)
            self.assertAlmostEqual(zoom, 1.1 ** 0.1, places=6)
            _, zoom = wheel(5.33, -12)
            self.assertAlmostEqual(zoom, 1.0, places=6)
            tab.ev("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Control'}))")
            _, zoom = wheel(-53.3, 120, ctrl=True)
            self.assertAlmostEqual(zoom, 1.1 ** 0.25, places=6)
            tab.ev("window.dispatchEvent(new KeyboardEvent('keyup', {key: 'Control'}))")
            _, zoom = wheel(-50, 0, ctrl=True)
            self.assertAlmostEqual(zoom, 1.1 ** 0.25 * 2.718281828459045 ** 0.5, places=6)
            _, zoom = wheel(-10000, 0, ctrl=True)
            self.assertEqual(zoom, 12)
            # The picture is enlarged at once and drawn sharp at the new size after the zooming pauses.
            tab.wait("viewer.drawn !== null && Math.abs(parseFloat(viewerCanvas.style.width) - viewerCanvas.width"
                     " / Math.min(window.devicePixelRatio || 1, viewerCanvas.width / parseFloat(viewerCanvas.style.width))) < 2")
            # Scrolling the caption scrolls it, and does not zoom.
            self.assertFalse(tab.ev("""(() => { const event = new WheelEvent('wheel', {deltaY: 100, bubbles: true, cancelable: true});
                document.getElementById('figure-dialog-caption').dispatchEvent(event); return event.defaultPrevented; })()"""))
            self.assertEqual(tab.ev("viewer.zoom"), 12)

    def test_a_pdf_kept_beside_the_board_replaces_its_picture_when_drawn(self):
        pdfjs = pdfjs_directory()
        if pdfjs is None:
            self.skipTest("needs pdf.js's build directory (set PDFJS_DIR)")
        import subprocess
        with HeadlessChrome(self) as chrome:
            raw = variant_board(chrome.folder)
            (chrome.folder / "p" / "page.pdf").write_bytes(pdf_page())
            subprocess.run([sys.executable, "-B", str(SCRIPTS_DIR / "pdf_script.py"), str(chrome.folder / "p" / "page.pdf")],
                           check=True, capture_output=True)
            (chrome.folder / "p" / "square.png").write_bytes(png(200, 200, (200, 40, 40)))
            raw["findings"][0]["figures"][0]["variants"][1] = {
                "label": "A", "raster": "p/square.png", "pdf_script": "p/page.pdf.js", "page": 1, "rulings": ["a"]}
            # The picture comes from a file, which taints the viewer's canvas for reading; record what is drawn
            # onto it instead, with the middle pixel of each drawn canvas (pdf.js draws the page off screen).
            tab = chrome.tab(chrome.board(raw, pdfjs), before_load="""
                window.__draws = [];
                const drawImage = CanvasRenderingContext2D.prototype.drawImage;
                CanvasRenderingContext2D.prototype.drawImage = function (source, ...rest) {
                  if (this.canvas.id === 'viewer-canvas') {
                    const pixel = source instanceof HTMLCanvasElement
                      ? [...source.getContext('2d').getImageData(source.width >> 1, source.height >> 1, 1, 1).data].slice(0, 3) : null;
                    window.__draws.push([source.constructor.name, pixel]);
                  }
                  return drawImage.call(this, source, ...rest);
                };""")
            tab.rule("F001", "a")
            self.open_viewer(tab, "F001")
            self.assertEqual(self.where(tab), ["F001", 0, 1])
            tab.wait("viewer.panelTimes && viewer.panelTimes.swap !== null")
            # The picture first, then the PDF page: the middle of the page is its blue square.
            self.assertEqual(tab.ev("window.__draws"), [["HTMLImageElement", None], ["HTMLCanvasElement", [51, 102, 204]]])
            self.assertTrue(tab.ev("document.getElementById('viewer-loading').hidden"))

    def test_a_named_board_keeps_its_rulings_and_notes_across_rebuilds(self):
        with HeadlessChrome(self) as chrome:
            board = chrome.board(variant_board(chrome.folder, board_id="spacing-review"))
            tab = chrome.tab(board)
            signature = tab.ev("DATASET_SIGNATURE")
            tab.rule("F001", "a")
            tab.rule("F003", "a")
            tab.ev("(() => { const note = document.querySelector('textarea[data-note-id=\"F003\"]'); note.value = 'wider reads better';"
                   " note.dispatchEvent(new Event('input', {bubbles: true})); })()")
            tab.wait("saveTimer === null")
            # The rebuilt board has changed findings (a new signature) and F001 no longer offers A.
            chrome.board(variant_board(chrome.folder, board_id="spacing-review", f001_options=("current", "b"),
                                       f003_title="Margins of the plates"))
            rebuilt = chrome.tab(board)
            self.assertNotEqual(rebuilt.ev("DATASET_SIGNATURE"), signature)
            self.assertEqual(rebuilt.ev("state.decisions.F003"), "a")
            self.assertEqual(rebuilt.ev("state.notes.F003"), "wider reads better")
            self.assertIsNone(rebuilt.ev("state.decisions.F001 || null"))
            self.assertEqual(rebuilt.ev("document.querySelector('input[name=\"decision-F003\"]:checked').value"), "a")
            self.assertIn("Kept 1 rulings and 1 notes", rebuilt.ev("document.getElementById('save-state').textContent"))

    def test_an_unnamed_board_keeps_its_work_per_build_and_hands_it_to_its_named_build(self):
        with HeadlessChrome(self) as chrome:
            board = chrome.board(variant_board(chrome.folder))
            tab = chrome.tab(board)
            tab.rule("F003", "a")
            chrome.board(variant_board(chrome.folder, f003_title="Margins of the plates"))
            changed = chrome.tab(board)
            self.assertIsNone(changed.ev("state.decisions.F003 || null"))
            # The same findings, now named: the board takes over the work saved under its signature.
            chrome.board(variant_board(chrome.folder, board_id="spacing-review"))
            named = chrome.tab(board)
            self.assertEqual(named.ev("STORAGE_KEY"), "decision-board-v1:spacing-review")
            self.assertEqual(named.ev("state.decisions.F003"), "a")


if __name__ == "__main__":
    unittest.main()
