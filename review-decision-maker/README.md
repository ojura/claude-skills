# Review Decision Maker

A Claude Code skill for taking a review report to verified decisions, implemented fixes, tests, and a final resolution ledger.

It also includes a reusable, self-contained HTML decision board derived from a real 50-finding branch review. The board is now data-driven and works with any findings JSON file.

## What it does

- Preserves every source finding and reviewer attribution.
- Verifies each claim against the current branch before editing.
- Uses `Resolved` when a comment is already addressed, `Fix` for accepted but unimplemented work, `Discuss` when reviewer input is still needed, `Defer` for intentional later work, and `Reject` when the requested change will not be adopted.
- Adapts the ruling labels to the material: that default set is the suggested one for code reviews, and `--decisions` (or a `decisions` field in the findings JSON) renames the set for other reviews, such as `Wipe completely`/`Trim`/`Merge with…`/`Keep`/`Discuss` for a memory-bank audit.
- Consolidates only findings with the same root cause and correction surface.
- Groups accepted fixes into coherent implementation batches.
- Requires targeted tests and a final seam review.
- Produces a resolution ledger that distinguishes the decision from the actual outcome.
- Generates a local browser board with filtering, notes, persistence, import, JSON and CSV export, and standalone HTML snapshots with decisions embedded.

## Build a board

```bash
python3 scripts/build_decision_board.py \
  examples/findings.json \
  /tmp/example-branch-review-board.html
```

Open `/tmp/example-branch-review-board.html` in a browser. The file has no external dependencies and sends no data anywhere.

The generator uses only the Python standard library.

## Input

The preferred JSON shape is:

```json
{
  "title": "Branch review findings",
  "source": "review-findings.json",
  "generated_from": ["correctness-review", "test-review"],
  "findings": [
    {
      "id": "F001",
      "severity": "high",
      "category": "correctness",
      "title": "Length validation happens after the buffer read",
      "locations": [{"file": "src/frame_reader.cpp", "line": "42-57"}],
      "agents": ["correctness-review"],
      "description": "What is wrong.",
      "evidence": "The concrete failing state.",
      "proposed_resolution": "A suggested correction."
    }
  ]
}
```

A finding can list its own choices in `options` (for example CURRENT and suggestions A and B, each tied to a decision of the board), which the board shows under the title and offers as that finding's only choices besides decisions such as Discuss. Figures can carry visual aids (drawn as a switchable overlay), a vector version (a page of a PDF file) and variants to flip between with the arrow keys, each standing for one of the finding's rulings; build with `--pdfjs node_modules/pdfjs-dist/build` to open them as vector pages. Large variants can stay beside the board as a picture and a one-page PDF written by `scripts/pdf_script.py`. A top-level `board_id` keeps a board's rulings and notes across rebuilds of changed findings. A finding can also carry `figures`: image paths, or objects with `path`, `caption` and `alt`, which the board shows beside the finding and enlarges on click. A raw findings array also works. See [`SKILL.md`](SKILL.md) for accepted aliases, the complete verification workflow, decision semantics, implementation gates, and the resolution ledger format.

## Board behavior

- The progress panel sticks to the top after it reaches the viewport, as one line with the count, the progress track and the decision-count buttons.
- Search and filters remain in the normal page flow. Reset local review work sits in this static filter panel.
- The table header sticks immediately below the progress panel.
- The lower action panel stays visible at the bottom and contains Next undecided, Hide decided, and the other review actions.
- On short-height or highly zoomed views, the progress panel returns to normal page flow so findings remain reachable above the bottom controls.
- HTML, JSON, clipboard, and CSV actions form one connected four-part button set with icons and rounded outer corners.
- Decisions and notes are stored in browser local storage under a signature of the finding content.
- Regenerating an unchanged dataset keeps its local state.
- Changing finding content produces a separate state, except on a board with a `board_id`, which keeps the rulings it still offers and the notes of the findings it still has.
- Exported decision JSON can be imported with merge or replace preview. Undo remains available until the next manual decision or note edit.
- Seeded `decision` and `note` fields become the board's reset state.
- Each finding's `figures` appear under its locations as embedded images (PNG, JPEG, GIF, WebP or SVG); a click shows one at full size.
- The enlarged view opens on the variant of the finding's ruling and frames it in the ruling's color. Left and right flip variants, up and down move through figures and on to the next finding, Page Up and Page Down move by finding, and a rulings panel (`D`) sets the ruling by click, `W` and `S`, or Space for the variant on screen, beside the finding's note.
- The wheel and touchpad zoom by 10% per wheel notch around the pointer (Ctrl four times finer), a pinch zooms by the fingers' scale, and dragging moves the picture.
- **Export HTML** downloads a standalone copy with the current decisions, notes, theme, and density embedded.
- Each exported HTML snapshot uses its own local-storage namespace, so other board state cannot override its embedded decisions.
- Source text is escaped both in HTML and in the embedded JSON script block, so `<`, `&` and `</script>` in a finding show as written.

## Test

```bash
python3 -m unittest discover -s test -v
```

The tests cover generation, the Resolved decision category and semantics, the sticky progress panel, static filters, bottom action panel, connected export buttons, embedded HTML snapshots, initial decisions, source-ID preservation, duplicate IDs, category symbols, token-shaped source text, unresolved template tokens, import preview and undo guards, CSV quoting, figure formats, `</script>` inside finding text, variants kept beside the board, and, in a headless Chrome, the enlarged view's keys, rulings panel, zoom steps, drawing of PDF pages over their pictures, rulings kept between tabs and across rebuilds of a named board.
