"""The Markdown in transcript.md and branches.md, written by render.py and read back by
verify.py: the line formats, how fields and timestamps are written, when a tool input string
gets a block of its own, and how a link to a downloaded file is written.

Every timestamp is written exactly as the source has it (ISO 8601 with its sub-second digits
and time zone). A message or block field is written as "<key> <value>" in its heading line,
except the fields written elsewhere; MESSAGE_ELSEWHERE and BLOCK_HEAD list them.
A field whose value is null, false or empty is left out, and the header of transcript.md says
so.
"""
import json
import os
import re
import urllib.parse

# A tool input string longer than this, or one holding a newline, is written as a fenced block
# of its own; the shorter ones are written together as one JSON block.
LONG_FIELD = 160

LANG = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".ts": "typescript",
        ".sh": "bash", ".md": "markdown", ".tex": "latex", ".html": "html", ".css": "css",
        ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".xml": "xml",
        ".svg": "xml", ".ps1": "powershell"}

LEFT_OUT_NOTE = ("A field whose value is null, false or empty is left out of the heading lines. "
                 "So is the export's message-level `text` field where it only repeats the message's "
                 "text blocks with a placeholder line for every other block; where it holds more, "
                 "that part is written out.")


def own_block(v):
    return isinstance(v, str) and ("\n" in v or len(v) > LONG_FIELD)


def fence(text, info=""):
    """A fenced block longer than any backtick run inside the text."""
    n = max([3] + [len(r) + 1 for r in re.findall(r"`+", text)])
    return "`" * n + info + "\n" + text + "\n" + "`" * n


def json_block(obj):
    return fence(json.dumps(obj, ensure_ascii=False, indent=2), "json")


def lang_for(path):
    return LANG.get(os.path.splitext(path or "")[1].lower(), "")


def input_lang(key, inp):
    """The fence language for the tool input field `key` written as a block of its own."""
    if key == "command":
        return "bash"
    if key in ("content", "old_string", "new_string"):
        return lang_for(inp.get("file_path") or inp.get("path") or "")
    return ""


def link_target(local):
    """The link destination for a file at the dump-relative path `local`."""
    return urllib.parse.quote(local, safe="/")


def file_link(local, label, image=False):
    label = (label or os.path.basename(local)).replace("[", "\\[").replace("]", "\\]")
    return f"{'!' if image else ''}[{label}]({link_target(local)})"


def not_downloaded_mark(fid):
    return f"file `{fid}` is not in files/manifest.json"


def not_downloaded(fid, label=None):
    return f"`{label or fid}` ({not_downloaded_mark(fid)}: not downloaded)"


# Fields of a files/manifest.json entry that the section shows elsewhere or that repeat the
# conversation: the link holds the path, and the message and its file entry hold the rest.
MANIFEST_ELSEWHERE = ("local", "name", "sandbox_path", "created_at", "message_uuid")


def downloaded(entry, label=None, image=False):
    """A link to a file listed in files/manifest.json, followed by the manifest's other fields:
    kind, size in bytes, and the endpoint and media type when the manifest records them."""
    return file_link(entry["local"], label, image) + f" ({fields(entry, MANIFEST_ELSEWHERE)})"


def value(v):
    """A field value as written in a heading line: a string as it is unless it holds a
    newline, anything else as JSON."""
    if isinstance(v, str) and "\n" not in v:
        return v
    return json.dumps(v, ensure_ascii=False)


def shown(v):
    return v not in (None, False, "", [], {})


def fields(d, skip=()):
    return " · ".join(f"{k} {value(v)}" for k, v in d.items() if k not in skip and shown(v))


def line(head, d, skip=()):
    f = fields(d, skip)
    return head + (" · " + f if f else "")


def message_anchor(uuid):
    return f'<a id="m-{uuid}"></a>'


def event_anchor(uuid):
    return f'<a id="e-{uuid}"></a>'


def who(m):
    return "User" if m["sender"] == "human" else "Claude"


def message_heading(m):
    return f"## #{m['index']} {who(m)} · {m['created_at']}"


# Message fields written elsewhere: in the heading, as blocks, as files and as pasted text.
MESSAGE_ELSEWHERE = ("uuid", "parent_message_uuid", "index", "sender", "created_at", "content",
                     "files", "attachments", "text")


def message_meta(m, ex, export_given):
    """The line under a message heading: its uuid, parent and other fields. ex is the export's
    copy of the message, if the export has one."""
    head = f"uuid `{m['uuid']}` · parent `{m['parent_message_uuid']}`"
    out = line(head, m, MESSAGE_ELSEWHERE)
    if ex and ex.get("parent_message_uuid") != m["parent_message_uuid"]:
        out += f" · parent in the export `{ex.get('parent_message_uuid')}`"
    return out + (" · not in the export" if export_given and not ex else "")


def export_only_note(em):
    """The line for a message only the export has, written in the section of the live message
    that holds the same tool results."""
    ids = ", ".join(f"`{b.get('tool_use_id')}`" for b in em.get("content") or [])
    return line(f"_The export stores the content of {ids} as a message of its own:_ uuid `{em['uuid']}`",
                em, ("uuid", "content", "text"))


EXPORT_ONLY_HEADING = "# Messages only the export has, with tool results missing from the live tree"


# For each block type: its heading word and the fields written elsewhere than the heading.
BLOCK_HEAD = {
    "text": ("**Text**", ("type", "text")),
    "thinking": ("**Thinking**", ("type", "thinking", "summaries", "signature")),
    "tool_use": ("**Tool call**", ("type", "name", "id", "input")),
    "tool_result": ("**Result**", ("type", "name", "tool_use_id", "is_error", "content", "file_deliveries")),
    "image": ("**Image**", ("type", "file_uuid")),
    "document": ("**Document**", ("type", "file_uuid")),
    "injected_prompt_block": ("**Injected prompt** (from the export)", ("type", "prompt")),
}


def block_heading(b):
    t = b.get("type")
    word, skip = BLOCK_HEAD.get(t, (f"**Block** `{t}`", ("type",)))
    if t == "tool_use":
        word += f" `{b.get('name')}` `{b.get('id')}`"
    elif t == "tool_result":
        word += (f" `{b['name']}`" if b.get("name") else "") + f" `{b.get('tool_use_id')}`"
        word += " · error" if b.get("is_error") else " · ok"
    elif t in ("image", "document"):
        word += f" `{b.get('file_uuid')}`"
    return line(word, b, skip)


def result_item_line(it):
    """The line under an image inside a tool result: the item's fields other than its type
    and file uuid."""
    return fields(it, ("type", "file_uuid"))


def file_line(f):
    """The fields of one entry of a message's files list, other than its uuid and name."""
    return fields(f, ("file_uuid", "file_name"))


def sent_note(tu):
    """The line under a text block that was sent with a SendUserMessage call."""
    extras = {k: v for k, v in (tu.get("input") or {}).items() if k != "message"}
    return (f"_Sent with `{tu.get('name')}` `{tu.get('id')}`"
            + (", other input " + json.dumps(extras, ensure_ascii=False) if extras else "") + "._")


def pasted_heading(a):
    return line(f"**Pasted text** `{a.get('file_name') or a.get('id')}`", a, ("file_name", "extracted_content"))


EXPORT_TEXT_HEADING = "**The export's `text` field, beyond the text blocks and the placeholder lines**"

FILES_HEADING = "**Files on this message:**"

SENT_ONLY_HEADING = "**Message sent with SendUserMessage** (from the export; the live tree does not show it)"


def sources_line(export, thinking, manifest_files, events):
    """The header line that lists the inputs used by render.py."""
    return ("Rendered from `conversation.json`"
            + (", `conversation.export.json`" if export else ", without `conversation.export.json`")
            + (", `thinking.json`" if thinking else ", without `thinking.json`")
            + f", `files/manifest.json` ({manifest_files} files)"
            + (", `session-events.jsonl`" if events else ", without `session-events.jsonl`") + ".")


EVENTS_HEADING = "# Messages from the Code session's events, missing from claude.ai's tree"


def event_heading(e):
    return f"## Message event {e['sequence_num']} · {e['created_at']}"


def event_meta(e):
    return line(f"uuid `{e['uuid']}` · claude.ai message `{e['bard_message_id']}`",
                {"sent": e.get("timestamp"), "received": e.get("received_at"), "priority": e.get("priority")})


def recall_line(e):
    r = e.get("recall")
    if not r:
        return "_The events lack a cancel_async_message request for this message._"
    body = (r.get("body") or {}).get("response")
    return (f"_The cancel_async_message request at event {r['request']} was answered at event "
            f"{r['response']} with {json.dumps(body, ensure_ascii=False)}._")


EVENT_REST_NOTE = "_The event's other payload fields are in session-events.jsonl._"


def event_note(e, recalled):
    """The line written in transcript.md after the message that precedes a message event."""
    what = "was recalled" if recalled else "is missing from claude.ai's tree"
    return (f"> The message sent at {e['created_at']} {what}; it is in "
            f"[branches.md](branches.md#e-{e['uuid']}).")
