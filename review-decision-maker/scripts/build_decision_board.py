#!/usr/bin/env python3
"""Build a self-contained HTML decision board from branch review findings."""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import re
import sys
from pathlib import Path
from typing import Any


DECISION_SCHEMA_VERSION = 2
DECISION_VALUE_PATTERN = re.compile(r"^[a-z][a-z0-9-]*$")
RESERVED_DECISION_VALUES = {"undecided", "all"}
PALETTE_SLOTS = {
    "purple": "--purple",
    "green": "--good",
    "blue": "--accent",
    "amber": "--warning",
    "red": "--critical",
    "orange": "--serious",
    "gray": "--neutral",
}
DEFAULT_SLOT_ORDER = ("purple", "green", "blue", "amber", "red", "orange", "gray")
DEFAULT_DECISIONS = (
    {"value": "resolved", "label": "Resolved", "slot": "purple"},
    {"value": "fix", "label": "Fix", "slot": "green"},
    {"value": "discuss", "label": "Discuss", "slot": "blue"},
    {"value": "defer", "label": "Defer", "slot": "amber"},
    {"value": "reject", "label": "Reject", "slot": "red"},
)
SEVERITY_ALIASES = {
    "critical": "critical",
    "blocker": "critical",
    "high": "high",
    "major": "high",
    "medium-high": "medium-high",
    "medium high": "medium-high",
    "medium_high": "medium-high",
    "medium": "medium",
    "moderate": "medium",
    "low-medium": "low-medium",
    "low medium": "low-medium",
    "low_medium": "low-medium",
    "low": "low",
    "minor": "low",
    "info": "low",
    "informational": "low",
}
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
LINE_PATTERN = re.compile(r"^(.*):(\d+(?:-\d+)?)$")
TOKEN_PATTERN = re.compile(r"@@[A-Z0-9_]+@@")
# Raster formats a browser shows inline, recognized by their first bytes.
FIGURE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)
# An SVG file is recognized by its <svg> root element, which may follow an XML
# declaration, processing instructions, comments and a doctype.
SVG_ROOT_PATTERN = re.compile(
    r"\A\ufeff?\s*(?:(?:<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^\[>]*(?:\[.*?\])?\s*>)\s*)*<svg[\s/>]",
    re.DOTALL,
)


def slugify(value: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or fallback


def display_name(value: str) -> str:
    words = re.sub(r"[-_]+", " ", value).strip().split()
    return " ".join(word.upper() if len(word) <= 3 else word.capitalize() for word in words)


def category_display_name(value: str) -> str:
    if re.fullmatch(r"[a-z0-9_-]+", value):
        return display_name(value)
    return value


def string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a string or an array of strings")
    result = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field} must contain only strings")
        if item.strip():
            result.append(item.strip())
    return result


def first_text(record: dict[str, Any], names: tuple[str, ...], default: str = "") -> str:
    for name in names:
        value = record.get(name)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"{name} must be a string")
            if value.strip():
                return value.strip()
    return default


def normalize_location(value: Any) -> dict[str, str]:
    if isinstance(value, str):
        match = LINE_PATTERN.match(value.strip())
        if match:
            return {"file": match.group(1).strip(), "line": match.group(2)}
        if not value.strip():
            raise ValueError("location strings cannot be empty")
        return {"file": value.strip(), "line": ""}

    if not isinstance(value, dict):
        raise ValueError("each location must be a string or object")

    file_name = value.get("file", value.get("path"))
    if not isinstance(file_name, str) or not file_name.strip():
        raise ValueError("each location object needs a non-empty file or path")
    line = value.get("line", value.get("lines", ""))
    if line is None:
        line = ""
    if not isinstance(line, (str, int)):
        raise ValueError("location line must be a string or integer")
    return {"file": file_name.strip(), "line": str(line).strip()}


def figure_media_type(data: bytes) -> str | None:
    for signature, media_type in FIGURE_SIGNATURES:
        if data.startswith(signature):
            return media_type
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if SVG_ROOT_PATTERN.match(data.decode("utf-8", errors="replace")):
        return "image/svg+xml"
    return None


def variant_rulings(variant: dict[str, Any], where: str) -> list[str]:
    """The rulings a variant stands for ("rulings": a list, or "option": one value). The viewer frames
    the variant in the ruling's colour while the finding has that ruling."""
    value = variant.get("rulings", variant.get("option"))
    if value is None:
        return []
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError(f"{where} rulings must be a ruling value or a list of them")
    return [v.strip() for v in values]


def load_figure(value: Any, base_dir: Path, finding_id: str, index: int) -> tuple[dict[str, str], str]:
    """Read one figure of a finding; return its metadata and its data URI."""
    if isinstance(value, str):
        value = {"path": value}
    if not isinstance(value, dict):
        raise ValueError(f"finding {finding_id} figure {index + 1} must be a path or an object")
    path_value = value.get("path", value.get("file"))
    if not isinstance(path_value, str) or not path_value.strip():
        raise ValueError(f"finding {finding_id} figure {index + 1} needs a non-empty path")
    caption = value.get("caption", "")
    alt = value.get("alt", "")
    if not isinstance(caption, str) or not isinstance(alt, str):
        raise ValueError(f"finding {finding_id} figure {index + 1} caption and alt must be strings")
    path = Path(path_value.strip())
    if not path.is_absolute():
        path = base_dir / path
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError(f"finding {finding_id} figure {index + 1}: cannot read {path}: {error.strerror}") from error
    media_type = figure_media_type(data)
    if media_type is None:
        raise ValueError(
            f"finding {finding_id} figure {index + 1}: {path} is not a PNG, JPEG, GIF, WebP or SVG image"
        )
    caption = caption.strip()
    meta = {
        "caption": caption,
        "alt": alt.strip() or caption or f"Figure {index + 1} of {finding_id}",
        "media_type": media_type,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    where = f"finding {finding_id} figure {index + 1}"
    if "aids" in value:
        meta["aids"] = normalize_aids(value["aids"], where)
    if "vector" in value:
        meta["vector"] = normalize_vector(value["vector"], base_dir, where)
    if "variants" in value:
        variants = value["variants"]
        if not isinstance(variants, list) or not variants:
            raise ValueError(f"{where} variants must be a non-empty array")
        meta["variants"] = []
        for number, variant in enumerate(variants):
            if not isinstance(variant, dict) or not isinstance(variant.get("label"), str) or not variant["label"].strip():
                raise ValueError(f"{where} variant {number + 1} needs a label")
            label = variant["label"].strip()
            vwhere = f"{where} variant {number + 1}"
            if "raster" in variant:
                entry = {"label": label, **normalize_raster_variant(variant, base_dir, vwhere)}
            else:
                entry = {"label": label, "vector": normalize_vector(variant.get("vector"), base_dir, vwhere)}
            caption = variant.get("caption")
            if caption is not None and not isinstance(caption, str):
                raise ValueError(f"{vwhere} caption must be a string")
            if caption and caption.strip():
                entry["caption"] = caption.strip()
            rulings = variant_rulings(variant, vwhere)
            if rulings:
                entry["rulings"] = rulings
            meta["variants"].append(entry)
    uri = f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"
    return meta, uri


def number_list(value: Any, length: int, where: str) -> list[float]:
    if (not isinstance(value, list) or len(value) != length
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value)):
        raise ValueError(f"{where} must be a list of {length} numbers")
    return [float(x) for x in value]


def normalize_aids(value: Any, where: str) -> dict[str, Any]:
    """Visual aids drawn over a figure: outlines (x0, y0, x1, y1) and dashed horizontal
    lines (x0, x1, y), in the coordinates of a width-by-height layout. Only numbers are
    accepted, so the overlay the board draws from them cannot carry markup."""
    if not isinstance(value, dict):
        raise ValueError(f"{where} aids must be an object")
    width, height = number_list([value.get("width"), value.get("height")], 2, f"{where} aids size")
    if width <= 0 or height <= 0:
        raise ValueError(f"{where} aids need a positive width and height")
    return {
        "width": width,
        "height": height,
        "rects": [number_list(r, 4, f"{where} aids rect") for r in value.get("rects", [])],
        "lines": [number_list(r, 3, f"{where} aids line") for r in value.get("lines", [])],
    }


def board_file(value: Any, base_dir: Path, where: str) -> str:
    """A file the board loads from its own folder when it is shown: a relative path below the findings
    file's folder, which is where the board must be written."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a relative path")
    relative = Path(value.strip())
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"{where} must be a relative path inside the board's folder; got {value!r}")
    if not (base_dir / relative).is_file():
        raise ValueError(f"{where}: {base_dir / relative} does not exist")
    return relative.as_posix()


def normalize_raster_variant(variant: dict[str, Any], base_dir: Path, where: str) -> dict[str, Any]:
    """A variant kept beside the board instead of inside it: a picture, shown at once, and optionally a
    one-page PDF stored as a script, drawn over the picture when pdf.js has read it. Large pages stay out
    of the HTML file this way, and the viewer reads only those it shows or draws ahead."""
    raster = board_file(variant["raster"], base_dir, f"{where} raster")
    with (base_dir / raster).open("rb") as handle:
        head = handle.read(4096)
    if figure_media_type(head) is None:
        raise ValueError(f"{where} raster {raster} is not a PNG, JPEG, GIF, WebP or SVG image")
    entry: dict[str, Any] = {"raster": raster, "vector": None}
    if variant.get("pdf_script") is not None:
        script = board_file(variant["pdf_script"], base_dir, f"{where} pdf_script")
        page = variant.get("page", 1)
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ValueError(f"{where} page must be a positive integer")
        entry["pdf_script"] = script
        entry["page"] = page
        # Its size, so that the viewer draws ahead only the pages it can read quickly.
        entry["pdf_bytes"] = (base_dir / script).stat().st_size
    return entry


def normalize_vector(value: Any, base_dir: Path, where: str) -> dict[str, Any]:
    """A vector variant of a figure: a page of a PDF file (with the aids drawn) and the
    page without them. The file is embedded once however many figures use it."""
    if not isinstance(value, dict):
        raise ValueError(f"{where} vector must be an object")
    path_value = value.get("path")
    if not isinstance(path_value, str) or not path_value.strip():
        raise ValueError(f"{where} vector needs a path")
    path = Path(path_value.strip())
    if not path.is_absolute():
        path = base_dir / path
    page, plain = value.get("page"), value.get("plain_page", value.get("page"))
    for number in (page, plain):
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError(f"{where} vector pages must be positive integers")
    return {"path": str(path.resolve()), "page": page, "plain_page": plain}


def normalize_severity(value: Any) -> str:
    if value is None:
        return "medium"
    if not isinstance(value, str):
        raise ValueError("severity must be a string")
    key = value.strip().lower()
    try:
        return SEVERITY_ALIASES[key]
    except KeyError as error:
        allowed = ", ".join(sorted(set(SEVERITY_ALIASES.values())))
        raise ValueError(f"unknown severity {value!r}; expected one of {allowed}") from error


def parse_decision_entry(entry: Any, index: int) -> dict[str, str]:
    if isinstance(entry, str):
        parts = [part.strip() for part in entry.split(":")]
        if len(parts) == 2:
            entry = {"value": parts[0], "label": parts[1]}
        elif len(parts) == 3:
            entry = {"value": parts[0], "label": parts[1], "slot": parts[2]}
        else:
            raise ValueError(
                f"decision {index + 1} must be value:Label or value:Label:slot; got {entry!r}"
            )
    if not isinstance(entry, dict):
        raise ValueError(f"decision {index + 1} must be a string or object")

    value = entry.get("value")
    if not isinstance(value, str) or not DECISION_VALUE_PATTERN.fullmatch(value):
        raise ValueError(
            f"decision {index + 1} value must match {DECISION_VALUE_PATTERN.pattern}; got {value!r}"
        )
    if value in RESERVED_DECISION_VALUES:
        raise ValueError(f"decision value {value!r} is reserved")

    label = entry.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError(f"decision {value!r} needs a non-empty label")

    slot = entry.get("slot", "")
    if slot and slot not in PALETTE_SLOTS:
        allowed = ", ".join(DEFAULT_SLOT_ORDER)
        raise ValueError(f"decision {value!r} slot must be one of {allowed}; got {slot!r}")

    parsed = {"value": value, "label": label.strip(), "slot": slot}
    show_total = entry.get("show_total", True)
    if not isinstance(show_total, bool):
        raise ValueError(f"decision {value!r} show_total must be true or false")
    if not show_total:
        # A decision that names each finding's own option, such as a letter A, B, C: its total
        # across findings adds up different choices, so the progress line leaves it out.
        parsed["show_total"] = False
    return parsed


def normalize_decisions(source: Any) -> list[dict[str, str]]:
    """Return the board's decision set: default, or from JSON list / CLI string."""
    if source is None:
        return [dict(entry) for entry in DEFAULT_DECISIONS]
    if isinstance(source, str):
        entries: list[Any] = [part for part in (piece.strip() for piece in source.split(",")) if part]
    elif isinstance(source, list):
        entries = source
    else:
        raise ValueError("decisions must be an array or a comma-separated string")

    decisions = [parse_decision_entry(entry, index) for index, entry in enumerate(entries)]
    # A finding with its own options offers only those among the option decisions, so a board can hold
    # many option values (A to L, say) while each row offers a few; colours repeat after seven.
    if not 2 <= len(decisions) <= 40:
        raise ValueError("between 2 and 40 decisions are supported (plus the automatic Undecided)")
    values = [decision["value"] for decision in decisions]
    if len(values) != len(set(values)):
        raise ValueError("decision values must be unique")

    claimed = {decision["slot"] for decision in decisions if decision["slot"]}
    available = [slot for slot in DEFAULT_SLOT_ORDER if slot not in claimed]
    cycle = available or list(DEFAULT_SLOT_ORDER)
    for index, decision in enumerate(d for d in decisions if not d["slot"]):
        decision["slot"] = cycle[index % len(cycle)]
    return decisions


def normalize_options(record: dict[str, Any], finding_id: str, allowed_decisions: set[str]) -> list[dict[str, str]]:
    """A finding's own choices: the current state and each suggestion, each tied to
    one decision of the board (for example current, a, b)."""
    source = record.get("options", [])
    if not isinstance(source, list):
        raise ValueError(f"finding {finding_id} options must be an array")
    options = []
    seen: set[str] = set()
    for index, entry in enumerate(source):
        if not isinstance(entry, dict):
            raise ValueError(f"finding {finding_id} option {index + 1} must be an object")
        value = entry.get("value")
        if not isinstance(value, str) or value not in allowed_decisions or value == "undecided":
            raise ValueError(
                f"finding {finding_id} option {index + 1} value must be one of the board's decisions; got {value!r}"
            )
        if value in seen:
            raise ValueError(f"finding {finding_id} has two options for {value!r}")
        seen.add(value)
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"finding {finding_id} option {value!r} needs a non-empty text")
        label = entry.get("label", "")
        if not isinstance(label, str):
            raise ValueError(f"finding {finding_id} option {value!r} label must be a string")
        options.append({"value": value, "label": label.strip(), "text": text.strip()})
    return options


def normalize_finding(
    record: Any, index: int, allowed_decisions: set[str], base_dir: Path = Path(".")
) -> tuple[dict[str, Any], str, str, list[str]]:
    if not isinstance(record, dict):
        raise ValueError(f"finding {index + 1} must be an object")

    finding_id = record["id"] if "id" in record else f"F{index + 1:03d}"
    if not isinstance(finding_id, str) or not ID_PATTERN.fullmatch(finding_id):
        raise ValueError(
            f"finding {index + 1} id must match {ID_PATTERN.pattern}; got {finding_id!r}"
        )

    title = first_text(record, ("title", "summary"))
    if not title:
        raise ValueError(f"finding {finding_id} needs title or summary")

    category = first_text(record, ("category", "type"), "uncategorized")
    locations_source = record.get("locations", record.get("location", []))
    if isinstance(locations_source, (str, dict)):
        locations_source = [locations_source]
    if not isinstance(locations_source, list):
        raise ValueError(f"finding {finding_id} locations must be an array")
    locations = [normalize_location(item) for item in locations_source]
    if not locations:
        locations = [{"file": "Location not supplied", "line": ""}]

    reviewers = string_list(
        record.get("agents", record.get("reviewers", record.get("reported_by"))),
        f"finding {finding_id} reviewers",
    )
    if not reviewers:
        reviewers = ["review"]

    description = first_text(
        record,
        ("description", "details"),
        title,
    )
    evidence = first_text(
        record,
        ("evidence", "failure_scenario", "rationale"),
        "No separate evidence was supplied.",
    )
    proposed_resolution = first_text(
        record,
        ("proposed_resolution", "suggested_fix", "resolution"),
        "No proposed resolution was supplied.",
    )

    decision = record.get("decision", "undecided")
    if not isinstance(decision, str) or decision not in allowed_decisions:
        raise ValueError(
            f"finding {finding_id} decision must be one of {', '.join(sorted(allowed_decisions))}"
        )
    note = record.get("note", "")
    if not isinstance(note, str):
        raise ValueError(f"finding {finding_id} note must be a string")

    options = normalize_options(record, finding_id, allowed_decisions)

    figures_source = record.get("figures", record.get("images", []))
    if isinstance(figures_source, (str, dict)):
        figures_source = [figures_source]
    if not isinstance(figures_source, list):
        raise ValueError(f"finding {finding_id} figures must be an array")
    figures = []
    figure_uris = []
    for figure_index, item in enumerate(figures_source):
        meta, uri = load_figure(item, base_dir, finding_id, figure_index)
        for number, variant in enumerate(meta.get("variants", [])):
            for value in variant.get("rulings", []):
                if value not in allowed_decisions or value == "undecided":
                    raise ValueError(f"finding {finding_id} figure {figure_index + 1} variant {number + 1}: "
                                     f"ruling {value!r} is not one of the board's decisions")
        figures.append(meta)
        figure_uris.append(uri)

    finding = {
        "id": finding_id,
        "severity": normalize_severity(record.get("severity")),
        "category": category,
        "title": title,
        "locations": locations,
        "agents": reviewers,
        "description": description,
        "evidence": evidence,
        "proposed_resolution": proposed_resolution,
    }
    if options:
        finding["options"] = options
    if figures:
        # Captions and checksums are part of the finding, so a changed image gives a new
        # dataset signature; the image data itself stays out of the embedded JSON.
        finding["figures"] = figures
    return finding, decision, note, figure_uris


def normalize_payload(
    raw: Any,
    input_file: Path,
    title_override: str | None,
    decisions_override: str | None = None,
) -> dict[str, Any]:
    if isinstance(raw, list):
        source_object: dict[str, Any] = {"findings": raw}
    elif isinstance(raw, dict):
        source_object = raw
    else:
        raise ValueError("input JSON must be an object or an array of findings")

    raw_findings = source_object.get("findings")
    if not isinstance(raw_findings, list) or not raw_findings:
        raise ValueError("input must contain a non-empty findings array")

    decisions = normalize_decisions(
        decisions_override if decisions_override is not None else source_object.get("decisions")
    )
    allowed_decisions = {"undecided"} | {decision["value"] for decision in decisions}

    findings: list[dict[str, Any]] = []
    initial_decisions: dict[str, str] = {}
    initial_notes: dict[str, str] = {}
    figure_data: dict[str, list[str]] = {}
    seen_ids: set[str] = set()
    base_dir = input_file.parent
    for index, record in enumerate(raw_findings):
        finding, decision, note, figure_uris = normalize_finding(
            record, index, allowed_decisions, base_dir
        )
        finding_id = finding["id"]
        if finding_id in seen_ids:
            raise ValueError(f"duplicate finding id {finding_id}")
        seen_ids.add(finding_id)
        findings.append(finding)
        if figure_uris:
            figure_data[finding_id] = figure_uris
        if decision != "undecided":
            initial_decisions[finding_id] = decision
        if note:
            initial_notes[finding_id] = note

    option_values = sorted({option["value"] for finding in findings for option in finding.get("options", [])})
    for finding in findings:
        seeded = initial_decisions.get(finding["id"])
        if seeded and seeded not in offered_decisions(finding, decisions, set(option_values)):
            raise ValueError(f"finding {finding['id']} decision {seeded!r} is not one of its options")

    generated_from = string_list(
        source_object.get("generated_from", source_object.get("reviewers")),
        "generated_from",
    )
    if not generated_from:
        generated_from = sorted({reviewer for finding in findings for reviewer in finding["agents"]})

    source = source_object.get("source", input_file.name)
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string")
    source = source.strip()

    title = title_override or source_object.get("title") or f"{input_file.stem} findings"
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title must be a non-empty string")
    title = title.strip()

    export_basename = source_object.get("export_basename") or slugify(title, "branch-review")
    if not isinstance(export_basename, str) or not export_basename.strip():
        raise ValueError("export_basename must be a non-empty string")
    export_basename = slugify(export_basename, "branch-review")

    # A board that is rebuilt as its material changes names itself, so that its rulings and notes stay
    # in the browser across rebuilds (each rebuild has a new dataset signature).
    board_id = source_object.get("board_id")
    if board_id is not None:
        if not isinstance(board_id, str) or not board_id.strip():
            raise ValueError("board_id must be a non-empty string")
        board_id = board_id.strip()

    signature_input = json.dumps(
        {"decision_schema_version": DECISION_SCHEMA_VERSION, "findings": findings},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    dataset_signature = hashlib.sha256(signature_input.encode("utf-8")).hexdigest()[:16]

    return {
        "source": source,
        "title": title,
        "export_basename": export_basename,
        "board_id": board_id,
        "generated_from": generated_from,
        "dataset_signature": dataset_signature,
        "decision_schema_version": DECISION_SCHEMA_VERSION,
        "decisions": decisions,
        "findings": findings,
        "initial_decisions": initial_decisions,
        "initial_notes": initial_notes,
        "option_values": option_values,
        "figure_data": figure_data,
        "vector_files": collect_vector_files(findings),
    }


def collect_vector_files(findings: list[dict[str, Any]]) -> list[str]:
    """Every PDF file the figures use, each once, and each figure's index into the list."""
    files: list[str] = []
    for finding in findings:
        for figure in finding.get("figures", []):
            for vector in [figure.get("vector")] + [v["vector"] for v in figure.get("variants", [])]:
                if vector is None:
                    continue
                if vector["path"] not in files:
                    data = Path(vector["path"]).read_bytes()
                    if not data.startswith(b"%PDF-"):
                        raise ValueError(f"{vector['path']} is not a PDF file")
                    files.append(vector["path"])
                vector["file"] = files.index(vector["path"])
    for finding in findings:
        for figure in finding.get("figures", []):
            for vector in [figure.get("vector")] + [v["vector"] for v in figure.get("variants", [])]:
                if vector is not None:
                    vector.pop("path", None)
    return files


def offered_decisions(
    finding: dict[str, Any], decisions: list[dict[str, str]], option_values: set[str]
) -> list[str]:
    """The decisions a finding offers. A decision that some finding uses as an option
    (such as a suggestion "b") is offered only by the findings that have that option;
    the other decisions (such as Discuss) are offered by every finding."""
    own = {option["value"] for option in finding.get("options", [])}
    if not own:
        return [decision["value"] for decision in decisions]
    return [
        decision["value"]
        for decision in decisions
        if decision["value"] in own or decision["value"] not in option_values
    ]


def render_options(finding: dict[str, Any], decisions: list[dict[str, str]]) -> str:
    options = finding.get("options", [])
    if not options:
        return ""
    labels = {decision["value"]: decision["label"] for decision in decisions}
    rows = []
    for option in options:
        value = html.escape(option["value"], quote=True)
        label = html.escape(option["label"] or labels[option["value"]])
        rows.append(
            f'<div class="option-item decision-{value}" data-option="{value}">'
            f"<dt>{label}</dt><dd>{html.escape(option['text'])}</dd></div>"
        )
    return f'\n          <dl class="option-list" aria-label="Choices">{"".join(rows)}</dl>'


def render_aids(aids: dict[str, Any] | None) -> str:
    if not aids:
        return ""
    width, height = aids["width"], aids["height"]
    shapes = [
        f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}"/>'
        for x0, y0, x1, y1 in aids["rects"]
    ] + [
        f'<line class="aid-guide" x1="{x0:.1f}" y1="{y:.1f}" x2="{x1:.1f}" y2="{y:.1f}"/>'
        for x0, x1, y in aids["lines"]
    ]
    if not shapes:
        return ""
    return (f'<svg class="aid-layer" viewBox="0 0 {width:.1f} {height:.1f}" preserveAspectRatio="none" '
            f'aria-hidden="true">{"".join(shapes)}</svg>')


def render_figures(finding: dict[str, Any], uris: list[str]) -> str:
    if not uris:
        return ""
    items = []
    for index, (meta, uri) in enumerate(zip(finding.get("figures", []), uris)):
        caption = html.escape(meta["caption"])
        label = html.escape(f"Enlarge: {meta['caption'] or meta['alt']}", quote=True)
        items.append(
            '<figure class="finding-figure">'
            f'<button class="figure-open" type="button" aria-label="{label}" '
            f'data-finding-id="{html.escape(finding["id"], quote=True)}" data-figure-index="{index}">'
            '<span class="figure-art">'
            f'<img src="{uri}" alt="{html.escape(meta["alt"], quote=True)}" loading="lazy" decoding="async">'
            f"{render_aids(meta.get('aids'))}</span>"
            "</button>"
            + (f"<figcaption>{caption}</figcaption>" if caption else "")
            + "</figure>"
        )
    return f'\n          <div class="figure-strip" aria-label="Examples">{"".join(items)}</div>'


def render_location(location: dict[str, str]) -> str:
    file_name = html.escape(location["file"], quote=True)
    line = html.escape(location["line"], quote=True)
    title = f"{file_name} line {line}" if line else file_name
    if line:
        body = f"{file_name}:<strong>{line}</strong>"
    else:
        body = file_name
    return f'<code class="location" title="{title}">{body}</code>'


def decision_pairs(decisions: list[dict[str, str]]) -> list[tuple[str, str]]:
    return [("undecided", "Undecided")] + [
        (decision["value"], decision["label"]) for decision in decisions
    ]


def render_decisions(finding_id: str, decisions: list[dict[str, str]], offered: list[str] | None = None,
                     own_labels: dict[str, str] | None = None) -> str:
    controls = []
    for value, label in decision_pairs(decisions):
        label = (own_labels or {}).get(value) or label
        if offered is not None and value != "undecided" and value not in offered:
            continue
        checked = " checked" if value == "undecided" else ""
        controls.append(
            f'<label class="decision-option decision-{value}">'
            f'<input type="radio" name="decision-{finding_id}" value="{value}" '
            f'data-finding-id="{finding_id}"{checked}><span>{html.escape(label)}</span></label>'
        )
    return "".join(controls)


def render_decision_css(decisions: list[dict[str, str]]) -> str:
    slots = [("undecided", "--neutral")] + [
        (decision["value"], PALETTE_SLOTS[decision["slot"]]) for decision in decisions
    ]
    lines = [f"    .stat-{value} .stat-mark {{ background: var({var}); }}" for value, var in slots]
    lines.append("")
    lines.extend(
        f"    .decision-{value} {{ --row-choice: var({var}); }}" for value, var in slots
    )
    return "\n".join(lines).lstrip()


def render_decision_stat_buttons(decisions: list[dict[str, str]], finding_count: int) -> str:
    buttons = []
    left_out = {decision["value"] for decision in decisions if decision.get("show_total") is False}
    for value, label in decision_pairs(decisions):
        count = finding_count if value == "undecided" else 0
        hidden = " hidden" if value in left_out else ""
        buttons.append(
            f'        <button class="stat-button stat-{value}" type="button" '
            f'data-stat-decision="{value}" aria-pressed="false"{hidden}>\n'
            f'          <span class="stat-mark" aria-hidden="true"></span>'
            f'<span class="stat-value" id="count-{value}">{count}</span>'
            f'<span class="stat-label">{html.escape(label)}</span>\n'
            f"        </button>"
        )
    return "\n".join(buttons).lstrip()


def render_decision_filter_options(decisions: list[dict[str, str]]) -> str:
    options = [
        f'            <option value="{value}">{html.escape(label)}</option>'
        for value, label in decision_pairs(decisions)
    ]
    return "\n".join(options).lstrip()


def render_decision_values_js(decisions: list[dict[str, str]]) -> str:
    return ", ".join(f"'{value}'" for value, _ in decision_pairs(decisions))


def render_decision_rank_js(decisions: list[dict[str, str]]) -> str:
    return ", ".join(
        f"'{value}': {rank}" for rank, (value, _) in enumerate(decision_pairs(decisions))
    )


def render_row(
    finding: dict[str, Any],
    order: int,
    decisions: list[dict[str, str]],
    figure_uris: list[str] | None = None,
    option_values: set[str] = frozenset(),
) -> str:
    finding_id = html.escape(finding["id"], quote=True)
    severity = html.escape(finding["severity"], quote=True)
    category = html.escape(finding["category"], quote=True)
    agents_value = html.escape("|".join(finding["agents"]), quote=True)
    primary_file = html.escape(finding["locations"][0]["file"], quote=True)
    locations = "".join(render_location(item) for item in finding["locations"])
    figures = render_figures(finding, figure_uris or [])
    options = render_options(finding, decisions)
    offered = offered_decisions(finding, decisions, set(option_values))
    agent_badges = "".join(
        f'<span class="agent-badge" title="{html.escape(agent, quote=True)}">'
        f'{html.escape(display_name(agent))}</span>'
        for agent in finding["agents"]
    )

    return f'''      <tr class="finding-row" id="finding-{finding_id}"
          data-finding-id="{finding_id}"
          data-severity="{severity}"
          data-category="{category}"
          data-agents="{agents_value}"
          data-file="{primary_file}"
          data-order="{order}"
          data-decision="undecided">
        <th scope="row" class="reference-cell">
          <a class="finding-id" href="#finding-{finding_id}" aria-label="Link to finding {finding_id}">{finding_id}</a>
          <span class="severity-badge severity-{severity}">{html.escape(display_name(finding["severity"]))}</span>
          <span class="category-label">{html.escape(category_display_name(finding["category"]))}</span>
        </th>
        <td class="finding-cell">
          <h2>{html.escape(finding["title"])}</h2>{options}
          <div class="locations" aria-label="Locations">{locations}</div>{figures}
          <details class="finding-details">
            <summary>Full description, evidence, and resolution</summary>
            <div class="detail-grid">
              <section>
                <h3>Description</h3>
                <p>{html.escape(finding["description"])}</p>
              </section>
              <section>
                <h3>Evidence</h3>
                <p>{html.escape(finding["evidence"])}</p>
              </section>
              <section class="resolution-panel">
                <h3>Proposed resolution</h3>
                <p>{html.escape(finding["proposed_resolution"])}</p>
              </section>
            </div>
          </details>
        </td>
        <td class="agents-cell">
          <div class="agent-list" aria-label="Reporting reviewers">{agent_badges}</div>
        </td>
        <td class="decision-cell">
          <fieldset>
            <legend class="visually-hidden">Decision for {finding_id}</legend>
            <div class="decision-options">{render_decisions(finding["id"], decisions, offered, {o["value"]: o["label"] for o in finding.get("options", []) if o["label"]})}</div>
          </fieldset>
        </td>
        <td class="note-cell">
          <label class="visually-hidden" for="note-{finding_id}">Note for {finding_id}</label>
          <textarea id="note-{finding_id}" data-note-id="{finding_id}" rows="2"
                    placeholder="Reason, caveat, owner, or follow-up..." spellcheck="true"></textarea>
          <div class="note-actions"><span class="note-hint" data-state="idle">Not saved yet</span><button class="row-advance" type="button">Save and next</button></div>
        </td>
      </tr>'''


def option_list(values: list[str], display) -> str:
    return "".join(
        f'<option value="{html.escape(value, quote=True)}">{html.escape(display(value))}</option>'
        for value in values
    )


def json_for_embedded_script(value: Any) -> str:
    # Writing "<" as \u003c keeps a "</script>" in finding text from ending the script
    # element early. JSON.parse reads \u003c back as "<".
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return serialized.replace("<", "\\u003c")


def board_relative_files(payload: dict[str, Any]) -> list[str]:
    """The files the board loads from its own folder: the pictures and PDF scripts of variants kept
    beside the board."""
    files = []
    for finding in payload["findings"]:
        for figure in finding.get("figures", []):
            for variant in figure.get("variants", []):
                files.extend(variant[key] for key in ("raster", "pdf_script") if key in variant)
    return files


def uses_pdfjs(payload: dict[str, Any]) -> bool:
    """Whether some figure has a PDF page to draw: an embedded vector page or a PDF script beside the board."""
    return bool(payload.get("vector_files")) or any(
        "pdf_script" in variant
        for finding in payload["findings"]
        for figure in finding.get("figures", [])
        for variant in figure.get("variants", [])
    )


def render_embedded_files(payload: dict[str, Any], pdfjs_dir: Path | None) -> str:
    """The vector PDFs and, when given, pdf.js, as base64 text the page decodes on demand."""
    blocks = []
    for index, path in enumerate(payload.get("vector_files", [])):
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        blocks.append(f'<script type="application/octet-stream" id="vector-file-{index}">{data}</script>')
    if pdfjs_dir is not None and uses_pdfjs(payload):
        for name, element_id in (("pdf.min.mjs", "pdfjs-module"), ("pdf.worker.min.mjs", "pdfjs-worker")):
            data = base64.b64encode((pdfjs_dir / name).read_bytes()).decode("ascii")
            blocks.append(f'<script type="application/octet-stream" id="{element_id}">{data}</script>')
    return "\n  ".join(blocks)


def render_board(payload: dict[str, Any], template_file: Path, pdfjs_dir: Path | None = None) -> str:
    template = template_file.read_text(encoding="utf-8")
    findings = payload["findings"]
    reviewers = sorted({reviewer for finding in findings for reviewer in finding["agents"]})
    categories = sorted({finding["category"] for finding in findings})
    reviewer_summary = "one reviewer" if len(reviewers) == 1 else f"{len(reviewers)} reviewers"

    decisions = payload["decisions"]
    figure_data = payload.get("figure_data", {})
    # The images are in the rows already; the embedded JSON keeps only their metadata.
    embedded = {key: value for key, value in payload.items() if key not in ("figure_data", "vector_files")}
    replacements = {
        "@@BOARD_TITLE@@": html.escape(payload["title"]),
        "@@FINDING_COUNT@@": str(len(findings)),
        "@@REVIEWER_SUMMARY@@": reviewer_summary,
        "@@CATEGORY_OPTIONS@@": option_list(categories, category_display_name),
        "@@AGENT_OPTIONS@@": option_list(reviewers, display_name),
        "@@FINDING_ROWS@@": "\n\n".join(
            render_row(item, index, decisions, figure_data.get(item["id"]), set(payload.get("option_values", [])))
            for index, item in enumerate(findings)
        ),
        "@@SOURCE_NAME@@": html.escape(payload["source"]),
        "@@FINDINGS_DATA@@": json_for_embedded_script(embedded),
        "@@DECISION_CSS@@": render_decision_css(decisions),
        "@@DECISION_STAT_BUTTONS@@": render_decision_stat_buttons(decisions, len(findings)),
        "@@DECISION_FILTER_OPTIONS@@": render_decision_filter_options(decisions),
        "@@DECISION_VALUES_JS@@": render_decision_values_js(decisions),
        "@@DECISION_RANK_JS@@": render_decision_rank_js(decisions),
        "@@EMBEDDED_FILES@@": render_embedded_files(payload, pdfjs_dir),
    }
    template_tokens = set(TOKEN_PATTERN.findall(template))
    expected_tokens = set(replacements)
    if template_tokens != expected_tokens:
        missing = sorted(expected_tokens - template_tokens)
        unknown = sorted(template_tokens - expected_tokens)
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if unknown:
            details.append(f"unknown: {', '.join(unknown)}")
        raise RuntimeError(f"template token mismatch ({'; '.join(details)})")

    # Substitute in one pass so token-shaped source text is never interpreted as a template token.
    return TOKEN_PATTERN.sub(lambda match: replacements[match.group(0)], template)


def parse_args() -> argparse.Namespace:
    package_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Build a self-contained branch review findings decision board."
    )
    parser.add_argument("input", type=Path, help="JSON findings file")
    parser.add_argument("output", type=Path, help="HTML file to write")
    parser.add_argument("--title", help="board title; defaults to input title or filename")
    parser.add_argument(
        "--decisions",
        help=(
            "comma-separated value:Label[:slot] decision set adapted to the review situation "
            "(e.g. \"wipe:Wipe completely,trim:Trim,merge:Merge with...,keep:Keep,discuss:Discuss\"); "
            "overrides the input's decisions field; default is the code-review set "
            "Resolved/Fix/Discuss/Defer/Reject"
        ),
    )
    parser.add_argument(
        "--pdfjs",
        type=Path,
        help=(
            "directory with pdf.js's pdf.min.mjs and pdf.worker.min.mjs (for example "
            "node_modules/pdfjs-dist/build); embedded so that figures with a vector variant "
            "open as vector pages"
        ),
    )
    parser.add_argument(
        "--template",
        type=Path,
        default=package_root / "assets" / "decision-board-template.html",
        help="decision board template",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        raw = json.loads(args.input.read_text(encoding="utf-8"))
        payload = normalize_payload(raw, args.input, args.title, args.decisions)
        # Variants kept beside the board are found by their paths relative to the findings file,
        # and the board loads them relative to its own location.
        if board_relative_files(payload) and args.output.resolve().parent != args.input.resolve().parent:
            raise ValueError(
                f"the board loads {len(board_relative_files(payload))} files from its own folder "
                f"(raster and pdf_script variants); write it into {args.input.resolve().parent}"
            )
        board = render_board(payload, args.template, args.pdfjs)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(board, encoding="utf-8")
    except (OSError, ValueError, json.JSONDecodeError, RuntimeError) as error:
        print(f"build_decision_board: {error}", file=sys.stderr)
        return 1

    print(
        f"wrote {args.output} with {len(payload['findings'])} findings "
        f"(signature {payload['dataset_signature']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
