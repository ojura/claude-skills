---
name: review-decision-maker
description: Verify, triage, decide, implement, and close a set of branch review findings without losing provenance or turning uncertain claims into fixes. Builds a reusable local HTML decision board with Resolved, Fix, Discuss, Defer, Reject, notes, filtering, persistence, import, JSON and CSV export, and standalone HTML snapshots with decisions embedded. Use when the user has findings from one or more reviewers, a review report, a findings JSON file, or an existing decision-board export and wants the branch findings resolved.
---

# Review decision maker

Take a set of review claims all the way to a verified branch and a complete resolution ledger.

The skill has two coupled products:

1. A decision record in which every source finding keeps its identity and receives one decision.
2. A branch in which every `fix` decision is implemented and tested, while every other decision has enough evidence to stand on its own.

The included board is a local, self-contained HTML file. It keeps decisions in browser local storage, supports import and export, can download a standalone HTML snapshot with the current decisions and notes embedded, and does not send data anywhere.

## Decision meanings

The ruling labels are generic: pick a set that fits the material under review. The five decisions below are the suggested set for merge-request and branch code reviews, and the rest of this document uses their names. For other review shapes, rename them to the actual outcomes the decider will choose between; for example, a memory-bank or documentation audit works better with `Wipe completely`, `Trim`, `Merge with…`, `Keep`, and `Discuss`. Whatever the names, keep the structure:

- a small set (2-7) of mutually exclusive outcomes, each still requiring a note that makes it auditable
- the automatic temporary `Undecided`, which is never a final state
- one `Discuss`-style ruling for decisions that genuinely need the reviewer or user
- an explicit statement of which rulings leave the review open (for the default set: `Fix`, `Discuss`, and `Undecided`)

Custom sets are passed to the board builder with `--decisions` or a top-level `decisions` field in the findings JSON (see the build step). Exports carry the custom values, so the resolution ledger and any importer must use the same set.

Use the five default board decisions consistently:

- **Resolved**: the reviewer's comment has already been adopted or otherwise addressed in the current branch. Record the current code, test, reply, or placement evidence that closes it.
- **Fix**: the reviewer's requested change should be adopted, but it has not been implemented yet. State the intended correction and required verification. Change the decision to Resolved after the implementation is complete and verified.
- **Discuss**: input is still needed from the reviewer before deciding whether to adopt the request. State the exact question and why repository evidence cannot answer it. After the reviewer responds, change it to Resolved, Fix, Defer, or Reject.
- **Defer**: the requested change is intentionally outside the current scope or is tracked for later. Name the scope reason and the durable follow-up location when one exists.
- **Reject**: the reviewer's requested change will not be adopted. Record the design reason, counterevidence, or superseding contract.
- **Undecided**: temporary only. The review has not yet been classified.

A decision and an implementation outcome are different facts. `Fix` means implementation is still outstanding. `Resolved` means the comment is already addressed. The resolution ledger records how that state was verified.

## Working files

Keep review artifacts away from source directories. A suitable default is `/tmp/<repo>-branch-review/`:

- `findings.normalized.json`: canonical source findings after structural normalization, before decisions.
- `decision-board.html`: generated browser board.
- `decisions.json`: board export or an equivalent machine-readable decision file.
- `decisions.html`: optional standalone board snapshot with the current decisions and notes embedded.
- `resolution.json`: final outcome ledger with changed files and tests.

Copy an artifact into the repository only when the user wants it tracked.

## Input contract

The board builder accepts either a raw JSON array or an object with a non-empty `findings` array. The preferred shape is:

```json
{
  "title": "Branch review findings",
  "source": "review-union.json",
  "generated_from": ["correctness-review", "test-review"],
  "findings": [
    {
      "id": "F001",
      "severity": "high",
      "category": "correctness",
      "title": "Short claim",
      "locations": [{"file": "src/file.cpp", "line": "40-52"}],
      "agents": ["correctness-review"],
      "description": "What is allegedly wrong.",
      "evidence": "Concrete state or input that produces the wrong result.",
      "proposed_resolution": "Reviewer suggestion, not yet accepted."
    }
  ]
}
```

Accepted aliases include `summary` for title, `failure_scenario` for evidence, `suggested_fix` for proposed resolution, `reviewers` or `reported_by` for agents, and string locations such as `src/file.cpp:40-52`.

An optional `figures` array (alias `images`) shows examples beside a finding, such as screenshots of the place it is about or a before-and-after comparison. Each entry is a path to a PNG, JPEG, GIF, WebP or SVG image, relative to the findings file, or an object `{"path": "shots/page-12.webp", "caption": "Page 12 before and after", "alt": "..."}`; `alt` defaults to the caption. The board embeds each image in its row as a data URI, so the HTML stays one self-contained file, shows it under the locations, outside the collapsed details, and enlarges it on click. Captions are searchable. The embedded JSON keeps only each figure's caption, alt text, media type and SHA-256, so a changed image gives a new dataset signature while the image data appears once.

A figure can carry three more fields. `aids` lists visual aids to draw over the picture, as numbers only: `{"width": W, "height": H, "rects": [[x0, y0, x1, y1], ...], "lines": [[x0, x1, y], ...]}` in the picture's layout coordinates; the board draws them as a vector overlay (red outlines, dashed blue guide lines), and its "Visual aids" switch hides or shows them everywhere. `vector` names a page of a PDF file with a vector version of the figure, `{"path": "figures.pdf", "page": 3, "plain_page": 4}`, where `page` has the aids drawn and `plain_page` does not; each PDF file is embedded once however many figures use it. `variants` lists variants of the same view to flip between, `[{"label": "CURRENT", "vector": {...}, "rulings": ["current"]}, {"label": "A", "vector": {...}, "rulings": ["a"]}]`. A variant's optional `rulings` (or `option` with one value) names the board decisions that the variant shows, and its optional `caption` replaces the figure's caption while the variant is on screen. A variant that stands for no ruling, such as an older reference, can sit among them.

A variant can also stay beside the board instead of inside it, for pages too large to embed: `{"label": "A", "raster": "pages/24-a.png", "pdf_script": "pages/24-a.pdf.js", "page": 1, "rulings": ["a"]}`. The viewer shows the `raster` picture at once and, when the optional `pdf_script` is given, draws that PDF page over it as soon as pdf.js has read it. A board opened from a file cannot read the files beside it with `fetch`, but it can load them as scripts: `python3 <skill-directory>/scripts/pdf_script.py pages/24-a.pdf` writes `pages/24-a.pdf.js`. Both paths are relative to the findings file and must stay inside its folder. The board loads them relative to its own location, so the builder writes such a board only into the findings file's folder.

When the builder is given `--pdfjs DIR` (a directory with pdf.js's `pdf.min.mjs` and `pdf.worker.min.mjs`, such as `node_modules/pdfjs-dist/build`), it embeds pdf.js, and an enlarged figure opens as its vector page drawn at the window's resolution. Without pdf.js, or for a figure without a vector variant, the enlarged view shows the picture with its overlay. The enlarged view works like this:

- Its bar shows the finding's place on the board and its figure's place in the finding (for example "Finding 3 / 12, figure 2 / 5"), the finding's title and the variant's label. In a window narrower than 1500 px the list of keys moves into a Keys button's tooltip.
- The left and right arrow keys flip through the variants (or, without variants, through the finding's figures). Up and down go to the finding's previous or next figure, at the matching variant (the same label, else the same ruling), and past its first or last figure to the previous or next finding with figures. Page Up and Page Down go to the first figure of the previous or next finding. The order of the findings is the board's current sort and filters.
- A figure opens on the variant that stands for the finding's ruling, framed in the ruling's colour. Without such a ruling it opens on the first variant that stands for any ruling, so list the variant that shows what stays in effect first.
- The rulings panel at the right lists the finding's own rulings, each with its option's text, and the finding's note. A click on a ruling sets it, as in the row, and shows the variant that stands for it. `W` and `S` set the previous or next ruling, Space sets the ruling that the variant on screen stands for, and `D` hides or shows the panel.
- The mouse wheel and touchpad scrolling zoom around the pointer. Each event zooms by 1.1 to the power of its distance in wheel notches, so a notch is one 10% step, touchpad scrolling zooms in fractions of a step as the fingers move, and zooming in and out by the same distance returns to the same zoom. The pixels per notch are measured from the browser's own wheel events. Ctrl makes the steps four times finer, a touchpad pinch zooms by the fingers' scale, `+`, `-` and `0` zoom in steps and back to the fit, dragging moves the picture, and `A` switches the aids.
- The picture is enlarged at once while zooming, and drawn sharp at the new size 180 ms after zooming pauses. A page zoomed in further than one canvas of 16 million pixels holds also gets a sharp drawing of its visible part when it stops moving.
- While a variant is on screen, the viewer draws off screen what the next keys would show (the variants on either side, the matching variant of the figures above and below, and the first figure of the findings before and after), so those keys show a finished picture.

A finding can also list its own choices in `options`, when the decision is between concrete alternatives rather than about a claim: `[{"value": "current", "text": "One gap, \\topsep, for all boxes"}, {"value": "a", "text": "\\topsep plus 12 pt; one page longer"}]`. Each `value` must be one of the board's decisions, and the board's set then names the choices, for example `current:CURRENT,a:A,b:B,c:C,discuss:Discuss,defer:Defer`. An optional `label` overrides the decision's label for that finding. The board shows a finding's options as a list under its title and offers only that finding's own choices among the decisions that any finding uses as an option; the other decisions (here Discuss and Defer) stay available to every finding, and a finding without `options` offers every decision. A seeded or imported decision that a finding does not offer is refused. Exports add `decision_text`, the text of the chosen option.

An optional top-level `decisions` array replaces the default ruling set, either as objects (`{"value": "wipe", "label": "Wipe completely", "slot": "red"}`) or as `"value:Label"` / `"value:Label:slot"` strings. Values are lowercase `[a-z][a-z0-9-]*`, 2 to 40 entries, unique; `undecided` and `all` are reserved. The optional `slot` names a board color: `purple`, `green`, `blue`, `amber`, `red`, `orange`, or `gray`; unset slots are assigned in that order, and the colors repeat after seven. A large set suits findings with their own `options`, for example letters A to L, because each finding offers only its own options. A decision object with `"show_total": false` is left out of the totals in the progress line; use it for decisions that name each finding's own option, such as the letters, where a total would add up different choices. The decision filter still offers it. Seeded `decision` fields are validated against the active set.

Severity values are `critical`, `high`, `medium-high`, `medium`, `low-medium`, and `low`. Missing severity defaults to `medium`. Preserve the reviewer's severity until verification, then change it only with a written reason.

If input findings already contain valid `decision` and `note` fields, the generated board uses them as its reset state. Browser-local work for the same dataset signature still takes precedence until reset or replaced by an import.

An optional top-level `board_id` names a board that is rebuilt while its material changes. Every build with changed findings has a new dataset signature, so an unnamed board keeps its browser-local work with the build it was done in. A named board keeps its rulings and notes under its name instead: a rebuilt board keeps every stored ruling that it still offers and the notes of the findings it still has, and reports how many it kept. Give every board its own name, because boards opened from files can share one browser storage (Chrome keeps one for all files), and two boards with the same name would take each other's work for findings with the same ID. When an existing board gets a `board_id`, it takes over the work saved for its current build.

## Procedure

### 1. Preserve and inspect the source

Read the complete findings source before changing it. Record its path, format, finding count, reviewer names, and whether IDs are already stable.

Never drop an input claim because its prose is awkward, its line number drifted, or another claim sounds similar. Preserve source IDs first. Consolidation happens only after the relationship is proved.

Inspect repository instructions, current branch state, working-tree changes, and the review target. Preserve unrelated working-tree changes and never reset or overwrite them. Do not create a branch, commit, push, or publish anything unless the user asked.

### 2. Normalize without deciding

Create `findings.normalized.json` with one entry per source finding.

Normalization may:

- assign stable IDs where none exist
- convert paths and line ranges into the canonical location shape
- normalize severity and category spelling
- copy reviewer names into `agents`
- split description, evidence, and proposed resolution into their own fields

Normalization must not:

- rewrite a claim into a stronger one
- accept the proposed fix
- merge two findings on title similarity alone
- discard a finding because the named line moved

Validate unique IDs and readable locations. Assign an ID only when the `id` field is absent. A present but invalid value, including an empty string, zero, or null, is an error because silently replacing it breaks the source-to-decision mapping. If an ID is merged later, keep it in a `merged_from` note or reject it as subsumed by the surviving ID.

### 3. Verify every finding against the current branch

A finding is not verified until the current code and the concrete failure path agree with it.

For each finding:

1. Open every named location and enough surrounding code to understand ownership and callers.
2. Follow the control or data flow needed to test the claim. Check declarations, implementations, tests, generated code, configuration, and documentation where the contract crosses those surfaces.
3. Reproduce or calculate the failure when practical. For a prose finding, compare the comment or documentation against current behavior and authoritative project vocabulary.
4. Check whether later branch edits already fixed it.
5. Write a compact verification note with current `file:line`, the triggering input or state, the observed wrong result, and any premise that remains unproved.
6. Reassess severity from impact and reachability, not from reviewer confidence.

Use these verification results internally:

- `confirmed`: the current branch demonstrates the defect
- `disproved`: the claimed failure does not occur
- `stale`: the named problem existed in an earlier state but not now
- `duplicate`: another finding has the same root cause and the same correction surface
- `choice-required`: the defect is real but multiple valid contracts remain
- `blocked`: verification needs unavailable data, hardware, credentials, or a user-owned premise

Do not convert `blocked` into `reject`. Report the missing evidence.

### 4. Consolidate only at the root cause

Two findings are duplicates only when one correction can satisfy both without losing a distinct contract, failure mode, or test obligation.

A shared file, similar wording, or overlapping symptoms is not enough. Keep separate findings when they need different tests, protect different callers, or disagree about the intended contract.

When consolidating:

- choose one canonical finding ID
- list every absorbed ID in its note
- preserve the strongest concrete failure scenario
- preserve every distinct location and test obligation
- mark absorbed findings `reject` with `subsumed by <ID>` rather than deleting them

The source count and the decision count must still match.

### 5. Build the decision board

For more than a few findings, or whenever the user wants a board, run:

```bash
python3 <skill-directory>/scripts/build_decision_board.py \
  /tmp/<repo>-branch-review/findings.normalized.json \
  /tmp/<repo>-branch-review/decision-board.html \
  --title "<branch> review findings"
```

Add `--decisions "wipe:Wipe completely,trim:Trim,merge:Merge with…,keep:Keep,discuss:Discuss"` to rename the ruling set for a non-code review; it overrides the input's `decisions` field. Renaming the rulings for unchanged findings keeps the same dataset signature: saved notes survive, and any stored ruling the new set does not know renders as Undecided again.

The HTML is complete on disk and can be opened directly. It provides:

- the progress panel sticky at the top after it reaches the viewport, as one line with the count, the progress track and the decision-count buttons
- a static Search and filter panel in the normal page flow, with Reset local review work in that panel
- a table header sticky immediately below the progress panel
- a bottom action panel that keeps Next undecided, Hide decided, and the other review actions visible
- a short-height fallback that returns the progress panel to normal page flow so zoomed and landscape views keep usable finding space
- one connected four-part icon button set for HTML snapshots, JSON download, JSON clipboard copy, and CSV download
- full-text search over findings and notes
- review-priority, severity, file, ID, and decision sorting
- expandable description, evidence, and proposed resolution
- example images from each finding's `figures`, shown in the row and enlarged on click
- each finding's `options` (CURRENT, suggestion A, B and so on) listed under its title, with only its own choices offered
- visual aids over the figures, with a switch that hides or shows them
- with `--pdfjs`, enlarged figures drawn as vector pages, and pages kept beside the board drawn over their pictures
- in the enlarged view, keys for variants, figures and findings, a rulings panel with the note, the variant of the finding's ruling framed in its color, zoom by wheel notch, touchpad and pinch, and the next keys' pictures drawn ahead
- per-finding Resolved, Fix, Discuss, Defer, Reject, and Undecided choices
- local persistence keyed by a signature of the finding content, or by the board's `board_id` across rebuilds
- import with merge or replace preview and one-step undo, available until the next manual decision or note edit
- standalone HTML export with the current decisions, notes, theme, and density embedded
- light, dark, and compact modes

The dataset signature excludes decisions and notes. Regenerating the same findings therefore keeps the same local board state, while changing finding content produces a separate state, unless the board has a `board_id`.

When the user makes decisions in the board, ask them to export JSON and provide the file path. Import that export as the authoritative machine-readable decision record. Do not infer browser-local decisions from the original generated HTML file.

Use **Export HTML** when the user wants a human-viewable archive or wants to hand the decided board to someone else. The downloaded file embeds every current decision and note, plus the selected theme and density. It also receives a snapshot-specific local-storage key, so unrelated local decisions for the same findings cannot override the embedded state. Reloading that snapshot still preserves edits made inside that snapshot. JSON remains the preferred artifact for further automated processing.

### 6. Complete the decision record

Every finding needs a decision and a note that makes the decision auditable:

- **Resolved note**: the current code, test, reply, or placement evidence that shows the reviewer's comment has already been addressed, plus any caveat that remains.
- **Fix note**: confirmed root cause, intended contract, correction surface, and required tests. Change Fix to Resolved after implementation and verification.
- **Discuss note**: the exact input still needed from the reviewer, the valid outcomes, and why code inspection cannot decide it. Replace Discuss with Resolved, Fix, Defer, or Reject after the reviewer responds.
- **Defer note**: why it is outside this branch and where the follow-up lives. If there is no durable tracker, say that plainly.
- **Reject note**: why the requested change will not be adopted, with current code, measured counterevidence, or the superseding contract.

Resolve what code and tests can answer without asking the reviewer. Use Discuss only when the reviewer's intent or acceptance is genuinely required. Group related questions so the reviewer sees the consequences together, but keep each finding's final note specific.

With a custom ruling set, restate this gate in that set's terms before classifying: which rulings close a finding, which keep the review open, and what evidence each note must hold.

Completion gate for classification:

- zero Undecided findings
- every source ID represented exactly once
- every Resolved has evidence that the comment is already addressed
- every Reject states why the requested change will not be adopted
- every Defer has a scope reason and follow-up status
- every Discuss states the exact reviewer input still needed
- every Fix has a testable implementation intent

A record with Discuss or Fix decisions is a valid working state, not a fully closed review.

### 7. Plan the fix batches

Group accepted fixes by root cause and dependency, not only by file. A good batch has one coherent contract and one verification story.

Order batches so foundational corrections land before dependent prose, API names, and tests. Typical order:

1. correctness and safety behavior
2. public contracts and data models
3. callers and integration paths
4. tests
5. comments, names, and documentation that describe the now-current behavior

Keep finding IDs attached to tasks and change notes. If implementation is non-trivial, enter plan mode, inspect the codebase, and wait for the user's explicit approval before leaving plan mode or editing.

### 8. Implement each fix from verified behavior

The reviewer's proposed resolution is a hypothesis. Use it only when it matches the repository's current architecture and contract.

For each fix batch:

1. Mark the batch in progress.
2. Re-read the exact edit surfaces immediately before changing them.
3. Make the smallest complete change that fixes the root cause across all affected surfaces.
4. Add or update the test that fails on the verified scenario.
5. Run the narrowest useful test first, then the relevant suite.
6. Inspect the diff for accidental scope growth and stale prose.
7. Record changed files, tests, and actual outcome for each finding ID.

Do not mark a finding fixed because the proposed lines changed. Mark it fixed only when the verified failure no longer occurs and the intended contract is exercised.

If a fix reveals that the decision was wrong, update the decision record instead of forcing the code to match it.

### 9. Re-review the changed seams

After the accepted fixes pass their targeted tests, review the relationships the patches changed:

- declaration versus implementation
- parser validation versus downstream arithmetic
- serializer versus round-trip tests
- UI signal source versus programmatic refresh
- comments and docs versus current behavior
- helper name versus its actual selection contract
- test name versus what the body exercises

Run an independent review of the final diff when the changed surface is broad. Reviewers should cite current `file:line` locations and concrete failure scenarios. Verify new findings before adding them to the set. Do not silently expand the original set with plausible but unverified claims.

### 10. Write the resolution ledger

Create `resolution.json` after implementation and testing:

```json
{
  "schema_version": 1,
  "source": "decisions.json",
  "findings": [
    {
      "id": "F001",
      "decision": "resolved",
      "decision_note": "The accepted change is implemented and verified.",
      "outcome": "fixed",
      "changed_files": ["src/file.cpp", "tests/file_test.cpp"],
      "tests": ["targeted test command: passed"],
      "evidence": "The original failure now returns the expected result."
    }
  ]
}
```

Allowed outcomes are:

- `fixed`: implemented and verified
- `rejected`: no code change, with counterevidence
- `deferred`: intentionally left for later
- `blocked`: verification, a user-owned choice, or accepted work could not be completed

Any `Fix`, `Discuss`, or `Undecided` decision keeps the review open. After a Fix is implemented and verified, change it to Resolved and record the `fixed` outcome. Do not report the review as closed while accepted work remains blocked.

## Delegation

Parallel verification is useful when findings span independent subsystems. Before delegating, read the source findings and the main contract surfaces yourself.

Partition agents by disjoint finding IDs or file groups. Give each agent:

- the exact finding IDs
- the named files and locations
- the requirement to verify current code, not endorse review prose
- the required report shape: verdict, current `file:line`, concrete failure scenario, root cause, proposed decision, and tests

Agents remain read-only during verification unless the user approved parallel implementation in isolated worktrees. The orchestrator owns cross-finding deduplication, severity calibration, user questions, and the final decision record.

Do not duplicate an agent's active verification yourself. Wait for the report, then synthesize across reports and inspect only the seams needed to resolve contradictions.

## Final report

Report:

- total source findings
- counts by Resolved, Fix, Discuss, Defer, Reject, and Undecided
- counts by final outcome
- changed files grouped by fix batch
- tests run with pass or failure status
- rejected findings with their counterevidence
- deferred or blocked findings with the exact next step
- paths to `decisions.json`, `decision-board.html`, optional `decisions.html`, and `resolution.json`

State plainly whether the review is fully closed. It is fully closed only when every source finding is Resolved, Defer, or Reject; every adopted change is implemented and verified; required tests pass; no Fix, Discuss, or Undecided decision remains; and every Defer is explicit and accepted.

## Included files

- `scripts/build_decision_board.py`: standard-library-only board generator.
- `scripts/pdf_script.py`: writes PDF files as scripts that a board opened from a file can load, for variants kept beside the board.
- `assets/decision-board-template.html`: reusable local board UI.
- `examples/findings.json`: accepted input example, including seeded decisions.
- `test/test_build_decision_board.py`: generator and escaping tests, and tests of the board's behavior in a headless Chrome (skipped without Chrome and the `websocket-client` package; the pdf.js tests also need `PDFJS_DIR`).
