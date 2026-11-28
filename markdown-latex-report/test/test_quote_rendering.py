"""Render quotation marks through both Makefile paths.

The body fonts disable TeX ligatures. Unicode quotation marks must therefore
survive Pandoc's body writer and the filter's nested table writers unchanged.
The PDF assertions also protect literal punctuation in prose and source code.
"""
from pathlib import Path
import subprocess
import tempfile
import unittest

import pymupdf

SKILL = Path(__file__).resolve().parents[1]
SOURCE = """---
title: Quotation rendering
lang: en-GB
numbersections: true
graphics: true
---

# Heading “quoted” {#sec:quotes}

Body “your callbacks”. Mixed “your `wrap_to_pi` function”.
Single ‘quoted words’ and student’s apostrophe.
Straight "quoted" and student's; literal -- and ---.
Glyphs en–dash and em—dash.
A [“quoted link”](https://example.com) and inline `"code" --`.

| “Table header” | Value |
|---|---|
| **“Section label”** | |
| “Table cell” | ‘Single cell’ |

Table: “Caption text”. {#tbl:quotes}

```python
# Literal “code” ‘single’ "straight" -- ---
# Preserve en–dash and em—dash.
```
"""


class QuoteRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="mlr-quotes-")
        cls.addClassCleanup(cls.directory.cleanup)
        root = Path(cls.directory.name)
        source = root / "quotation_probe.md"
        source.write_text(SOURCE, encoding="utf-8")
        cls.rendered = {}
        for target in ("all", "check"):
            output = root / (target + ".pdf")
            checked = root / (target + "-check")
            command = [
                "make", "--no-print-directory", target,
                "REPORT=" + str(source),
                "OUT=" + str(output),
                "CHARTS_DIR=" + str(root / "charts"),
                "CHECK_DIR=" + str(checked),
            ]
            result = subprocess.run(
                command, cwd=SKILL, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            if result.returncode:
                raise RuntimeError(
                    target + " build failed:\n" + result.stdout[-8000:]
                )
            pdf = output if target == "all" else checked / "quotation_probe.pdf"
            with pymupdf.open(pdf) as document:
                cls.rendered[target] = " ".join(
                    page.get_text() for page in document
                )
            cls.rendered[target] = " ".join(cls.rendered[target].split())

    def test_quotes_in_all_render_paths(self):
        expected = (
            "Heading “quoted”",
            "Body “your callbacks”",
            "Mixed “your wrap_to_pi function”",
            "Single ‘quoted words’",
            "student’s apostrophe",
            "“quoted link”",
            "“Table header”",
            "“Table cell”",
            "‘Single cell’",
            "“Section label”",
            "“Caption text”",
        )
        for target, text in self.rendered.items():
            with self.subTest(target=target):
                for phrase in expected:
                    self.assertIn(phrase, text)

    def test_literal_punctuation_and_code(self):
        expected = (
            'Straight "quoted" and student\'s; literal -- and ---.',
            "Glyphs en–dash and em—dash.",
            'inline "code" --.',
            '# Literal “code” ‘single’ "straight" -- ---',
            "# Preserve en–dash and em—dash.",
        )
        for target, text in self.rendered.items():
            with self.subTest(target=target):
                for phrase in expected:
                    self.assertIn(phrase, text)

    def test_production_and_check_text_agree(self):
        self.assertEqual(self.rendered["all"], self.rendered["check"])


if __name__ == "__main__":
    unittest.main()
