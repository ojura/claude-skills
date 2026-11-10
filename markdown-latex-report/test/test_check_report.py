"""Tests of tools/check_report.py. `make test` runs them and passes pandoc's
input format of the build in PANDOC_READER.

detached_captions: which caption lines pandoc attaches to a table and which it
leaves as paragraphs. Each case is a Markdown document and the lines the checker
must report for it. The starter template is checked with the same function,
because `make check` does not build it. The tests need pandoc.
"""
import os
import sys
import unittest

SKILL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(SKILL, "tools"))
import check_report  # noqa: E402

READER = os.environ["PANDOC_READER"]
TABLE = "| Term | Meaning |\n|------|---------|\n| one  | two     |\n"
DIV = "::: {.widths-from-dashes}\n\n" + TABLE + "\n:::\n"
GRID = ("+---------------+---------------+\n| Term          | Meaning       |\n"
        "+===============+===============+\n| Table: a cell | : another     |\n"
        "|               |               |\n| second para   | cell          |\n"
        "+---------------+---------------+\n")
MULTILINE = ("-------------------------------------\nTerm        Meaning\n"
             "----------- -------------------------\n: first     a cell that\n"
             "            spans lines\n\nTable: x    another cell\n"
             "-------------------------------------\n")
LONG = "Table: `darkness_control::reheatCycle` and `slot_control::releaseWalls` timings over 240 units,"


def inside(text, prefix):
    """The text as the content of a list item (prefix of spaces) or a quote (prefix "> ")."""
    return "".join((prefix + l if l else prefix.rstrip()) + "\n" for l in text.rstrip("\n").split("\n"))


# name: (Markdown, the reported lines as they stand in the Markdown)
CASES = {
    "after the div": ("Intro.\n\n" + DIV + "\nTable: After the div. {#tbl:a}\n\nNext.\n",
                      ["Table: After the div. {#tbl:a}"]),
    "inside the div": ("Intro.\n\n::: {.widths-from-dashes}\n\n" + TABLE + "\nTable: Inside the div. {#tbl:b}\n\n:::\n", []),
    "before the div": ("Intro.\n\nTable: Before the div.\n\n" + DIV, ["Table: Before the div."]),
    "after the table": ("Intro.\n\n" + TABLE + "\nTable: After the table. {#tbl:c}\n\nNext.\n", []),
    "after the table without a blank line": ("Intro.\n\n" + TABLE + "Table: No blank line.\n\nNext.\n", []),
    "before the table": ("Intro.\n\nTable: Before the table.\n\n" + TABLE + "\nNext.\n", []),
    "a comment between": ("Intro.\n\n" + TABLE + "\n<!-- a comment -->\n\nTable: After a comment.\n\nNext.\n",
                          ["Table: After a comment."]),
    "lower case, attached": ("Intro.\n\n" + TABLE + "\ntable: Lower case.\n", []),
    "lower case, after the div": ("Intro.\n\n" + DIV + "\ntable: Lower case.\n", ["table: Lower case."]),
    "colon alone, attached": ("Intro.\n\n" + TABLE + "\n: Short form.\n", []),
    "colon alone, after the div": ("Intro.\n\n" + DIV + "\n: Short form. {#tbl:g}\n", [": Short form. {#tbl:g}"]),
    "colon alone, after a heading": ("# Head\n\n: Without a term or a table.\n", [": Without a term or a table."]),
    "definition list": ("Intro.\n\nTerm\n: The definition.\n\nOther\n\n: A loose definition.\n", []),
    "marker alone on its line, attached": ("Intro.\n\n" + TABLE + "\nTable:\nThe caption.\n", []),
    "marker alone on its line, after the div": ("Intro.\n\n" + DIV + "\nTable:\nThe caption.\n", ["Table:"]),
    "long caption that starts with code": ("Intro.\n\n" + DIV + "\n" + LONG + "\nmeasured at 28 ms resolution. {#tbl:l}\n",
                                           [LONG]),
    "the same text three times, the second attached": (
        "Intro.\n\n" + DIV + "\nTable: Results.\n\nMiddle.\n\n" + TABLE + "\nTable: Results.\n\nMore.\n\n" + DIV + "\nTable: Results.\n",
        [(11, "Table: Results."), (31, "Table: Results.")]),
    "in a list item, attached": ("1.  Item.\n\n" + inside(TABLE + "\nTable: In a list item.\n", "    "), []),
    "in a list item, after the div": ("1.  Item.\n\n" + inside(DIV + "\nTable: In a list item.\n", "    "),
                                      ["Table: In a list item."]),
    "in a quote, attached": ("Intro.\n\n" + inside(TABLE + "\nTable: In a quote.\n", "> "), []),
    "in a quote, after the div": ("Intro.\n\n" + inside(DIV + "\nTable: In a quote.\n", "> "), ["> Table: In a quote."]),
    "list items that start with the marker": ("Intro.\n\n- Table: the numbers.\n\n- Figure: the plot.\n", []),
    "the marker inside a paragraph": ("Intro and the words\nTable: are inside a paragraph.\n\n" + TABLE, []),
    "fenced code": ("Intro.\n\n```markdown\n\nTable: In a listing.\n\n: also\n```\n\n```\n\nTable: In a listing.\n```\n\n"
                    + TABLE + "\nTable: In a listing.\n", []),
    "indented code": ("Intro.\n\n    first\n\n    Table: In a listing.\n\n" + TABLE + "\nTable: In a listing.\n", []),
    "raw LaTeX": ("Intro.\n\n```{=latex}\nTable: in a raw block.\n```\n\n\\begin{center}\nTable: in an environment.\n\\end{center}\n\n"
                  + TABLE + "\nTable: Attached.\n", []),
    "grid table cells": ("Intro.\n\n" + GRID + "\nNext.\n", []),
    "multiline table cells": ("Intro.\n\n" + MULTILINE + "\nTable: A multiline table.\n\nNext.\n", []),
    "title block and metadata": ("% Table: a title\n% An author\n\n---\nlang: en-GB\nsubject: \"Table: metadata\"\n---\n\n"
                                 + DIV + "\nTable: After the div.\n", ["Table: After the div."]),
    "letters outside ASCII": ("Uvod s θ i č.\n\n" + DIV + "\nTable: Kašnjenje od 0.05° do 0.08°.\n",
                              ["Table: Kašnjenje od 0.05° do 0.08°."]),
    "a document without caption lines": ("Intro.\n\n" + DIV + "\nNext.\n", []),
}


class DetachedCaptions(unittest.TestCase):
    def test_cases(self):
        for name, (md, want) in CASES.items():
            lines = md.split("\n")
            want = sorted(w if isinstance(w, tuple) else
                          (next(n for n, l in enumerate(lines, 1) if l.strip() == w), w) for w in want)
            with self.subTest(name):
                self.assertEqual(check_report.detached_captions(md, READER), (want, None))

    def test_template(self):
        with open(os.path.join(SKILL, "templates", "report.md"), encoding="utf-8") as f:
            md = f.read()
        self.assertTrue([l for l in md.split("\n") if l.startswith("Table:")])
        self.assertEqual(check_report.detached_captions(md, READER), ([], None))

    def test_pandoc_refuses_the_reader(self):
        found, error = check_report.detached_captions("Intro.\n\nTable: A caption.\n", "nosuchformat")
        self.assertEqual(found, [])
        self.assertIn("pandoc failed on the Markdown", error)

    def test_pandoc_is_missing(self):
        saved = os.environ["PATH"]
        os.environ["PATH"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "no-such-directory")
        try:
            found, error = check_report.detached_captions("Intro.\n\nTable: A caption.\n", READER)
        finally:
            os.environ["PATH"] = saved
        self.assertEqual(found, [])
        self.assertIn("pandoc did not start", error)


if __name__ == "__main__":
    unittest.main()
