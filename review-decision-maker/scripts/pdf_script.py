#!/usr/bin/env python3
"""Write PDF files as scripts that a decision board opened from a file can load.

A board opened from a file cannot read the files beside it with fetch, but it can load them as script
elements. For each PDF given, this writes <name>.pdf.js beside it. The script puts the PDF's bytes,
base64-encoded, into window.__boardPdf under the path the board loaded it by, so it works wherever it
sits. A figure variant then names it: {"label": "A", "raster": "pages/a.png", "pdf_script": "pages/a.pdf.js"}.

Usage: pdf_script.py FILE.pdf [FILE.pdf ...]
"""

import base64
import sys
from pathlib import Path


def pdf_script(data: bytes) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return ('(window.__boardPdf = window.__boardPdf || {})'
            f'[document.currentScript.getAttribute("src")] = "{encoded}";\n')


def main(arguments: list[str]) -> int:
    if not arguments:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    for name in arguments:
        source = Path(name)
        data = source.read_bytes()
        if not data.startswith(b"%PDF-"):
            print(f"pdf_script: {source} is not a PDF file", file=sys.stderr)
            return 1
        target = source.with_name(source.name + ".js")
        target.write_text(pdf_script(data), encoding="ascii")
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
