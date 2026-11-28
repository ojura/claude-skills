"""Render a fetched claude.ai conversation to Markdown, every block in full.

usage: python3 -I render.py <conv_dir>

Reads conversation.json (the live tree) and files/manifest.json (files.py) from <conv_dir>,
and, when they are there, conversation.export.json (extract_export.py), thinking.json
(session_thinking.py) and session-events.jsonl (session_events.py). The header of
transcript.md lists the inputs used.

Writes transcript.md: the conversation's fields, then the active branch, from the first
message to the current leaf. Writes branches.md: every other message, in branches, followed
by the messages that reached the Code session from claude.ai and are missing from claude.ai's
tree, such as recalled messages (session_records.py). transcript.md has a line pointing to
each of those after the last active-branch message created at or before it.

export_join.py gives the blocks of a message in order, markdown_format.py the format of each
line, and verify.py checks the result against the sources.
"""
import sys, os, json, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import markdown_format as F
import thinking_key
import session_records
from export_join import blocks_in_order, block_key, sent_messages, export_text_rest, export_only

conv_dir = sys.argv[1]
convo = json.load(open(os.path.join(conv_dir, "conversation.json")))
exp_path = os.path.join(conv_dir, "conversation.export.json")
export = json.load(open(exp_path)) if os.path.exists(exp_path) else None
manifest = json.load(open(os.path.join(conv_dir, "files", "manifest.json")))
msgs = convo["chat_messages"]
by = {m["uuid"]: m for m in msgs}
ex_by = {m["uuid"]: m for m in export["chat_messages"]} if export else {}
attachments = {a["id"]: a for m in msgs for a in m.get("attachments") or []}
tp = os.path.join(conv_dir, "thinking.json")
THINK = json.load(open(tp)) if os.path.exists(tp) else None
eo = export_only(msgs, export)
ev_path = os.path.join(conv_dir, "session-events.jsonl")
events, first_event_at = session_records.load(ev_path, set(by)) if os.path.exists(ev_path) else ([], None)


def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def link(fid, label=None, image=False):
    e = manifest.get(fid)
    return F.downloaded(e, label, image) if e else F.not_downloaded(fid, label)


def render_input(inp):
    """The short fields as one JSON block, then each long or multi-line string as its own block."""
    if not isinstance(inp, dict):
        return [F.json_block(inp)]
    simple = {k: v for k, v in inp.items() if not F.own_block(v)}
    out = [F.json_block(simple)] if simple or not inp else []
    for k, v in inp.items():
        if F.own_block(v):
            out += [f"`{k}`:", F.fence(v, F.input_lang(k, inp))]
    return out


def render_result_items(items):
    if isinstance(items, str):
        return [F.fence(items)]
    out = []
    for it in items or []:
        if isinstance(it, dict) and it.get("type") == "text":
            out.append(F.fence(it.get("text") or ""))
        elif isinstance(it, dict) and it.get("type") == "image" and it.get("file_uuid"):
            extra = F.result_item_line(it)
            out.append(link(it["file_uuid"], image=True) + (" · " + extra if extra else ""))
        else:
            out.append(F.json_block(it))
    return out


def render_result(tr):
    out = [F.block_heading(tr)] + render_result_items(tr.get("content"))
    for d in tr.get("file_deliveries") or []:
        out.append(f"- delivered `{d.get('path')}`: {link(d.get('file_uuid'))}")
    return out


def render_thinking(b, t, ex_block):
    out = [F.block_heading(b)]
    if b.get("summaries"):
        out.append("\n".join("- " + (s.get("summary") or "") for s in b["summaries"]))
    if b.get("thinking"):
        out += ["_Thinking text from claude.ai:_", F.fence(b["thinking"])]
    if ex_block and ex_block.get("thinking") and ex_block.get("thinking") != b.get("thinking"):
        out += ["_Thinking text from the export:_", F.fence(ex_block["thinking"])]
    if ex_block and ex_block.get("signature"):
        out.append(f"<details><summary>signature from the export ({len(ex_block['signature'])} characters)</summary>\n\n"
                   + F.fence(ex_block["signature"]) + "\n\n</details>")
    if t:
        how = f", matched by time, {t['seconds_apart']} s apart" if t.get("matched_by") == "time" else ""
        src = f"The Code session's event {t['sequence_num']}{how}"
        if t["thinking"] and t.get("same_as_summaries"):
            out.append(f"_{src} holds these summary lines as its thinking text, and a last line with only … on it._")
        elif t["thinking"]:
            out += [f"_{src} holds this thinking text:_", F.fence(t["thinking"])]
        else:
            out.append(f"_{src} holds an empty thinking text._")
        if t.get("signature"):
            out.append(f"<details><summary>signature from event {t['sequence_num']} ({len(t['signature'])} characters), "
                       "which holds the reasoning, encrypted</summary>\n\n" + F.fence(t["signature"]) + "\n\n</details>")
        else:
            flags = [k for k in ("aborted", "is_virtual") if t.get(k)]
            out.append("_The event's signature is empty"
                       + (f"; the event is marked {' and '.join(flags)}" if flags else "") + "._")
    elif THINK is not None:
        note = "_session_thinking.py did not match this block to a thinking event of the Code session"
        if first_event_at and b.get("stop_timestamp") and when(b["stop_timestamp"]) < when(first_event_at):
            note += f"; the block ended at {b['stop_timestamp']}, before the session's first event at {first_event_at}"
        out.append(note + "._")
    elif not b.get("thinking"):
        out.append("_The thinking text is empty in claude.ai, and this was rendered without thinking.json, "
                   "the file that matches thinking blocks to the Code session's events._")
    return out


def render_block(b, sent, t, ex_block):
    """One content block. `sent` is the message's sent_messages() result; a text block takes
    its pair out of it."""
    typ = b.get("type")
    if typ == "thinking":
        return render_thinking(b, t, ex_block)
    out = [F.block_heading(b)]
    if typ == "text":
        txt = b.get("text") or ""
        out.append(txt)
        if sent.get(txt):
            tu, tr = sent[txt].pop(0)
            out.append(F.sent_note(tu))
            if tr is not None:
                out += render_result(tr)
    elif typ == "tool_use":
        out += render_input(b.get("input"))
    elif typ == "tool_result":
        out = render_result(b)
    elif typ == "image":
        out.append(link(b.get("file_uuid"), image=True))
    elif typ == "document":
        fid = b.get("file_uuid")
        if fid in manifest:
            out.append(link(fid, b.get("title")))
        elif fid in attachments:
            out.append(f"Pasted text `{fid}`: its full text is under Pasted text below.")
        else:
            out.append(F.not_downloaded(fid, b.get("title")))
    elif typ == "injected_prompt_block":
        out.append(F.fence(b.get("prompt") or ""))
    else:
        out.append(F.json_block(b))
    return out


def render_message(m):
    ex = ex_by.get(m["uuid"])
    out = [F.message_anchor(m["uuid"]), F.message_heading(m), F.message_meta(m, ex, export is not None)]
    sent = sent_messages(m, ex)
    k_of = {id(b): k for k, b in enumerate(b for b in m.get("content") or [] if b.get("type") == "thinking")}
    ex_blocks = {block_key(b): b for b in (ex or {}).get("content") or []}
    for b in blocks_in_order(m, ex):
        t = None
        if b.get("type") == "thinking" and THINK is not None and id(b) in k_of:
            t = THINK.get(thinking_key.make(m["uuid"], k_of[id(b)]))
        out += render_block(b, sent, t, ex_blocks.get(block_key(b)) if b.get("type") == "thinking" else None)
    for pairs in sent.values():
        for tu, tr in pairs:
            out.append(F.SENT_ONLY_HEADING)
            out += render_input(tu.get("input"))
            if tr is not None:
                out += render_result(tr)
    rest = export_text_rest(ex)
    if rest:
        out += [F.EXPORT_TEXT_HEADING, F.fence(rest)]
    if m.get("files"):
        out.append(F.FILES_HEADING)
        out.append("\n".join(f"- {link(f.get('file_uuid'), f.get('file_name'))} · {F.file_line(f)}" for f in m["files"]))
    for a in m.get("attachments") or []:
        out += [F.pasted_heading(a), F.fence(a.get("extracted_content") or "")]
    out += [F.export_only_note(em) for em in eo.get(m["uuid"], [])]
    return "\n\n".join(out) + "\n"


def render_event(e):
    out = [F.event_anchor(e["uuid"]), F.event_heading(e), F.event_meta(e), F.recall_line(e)]
    content = e.get("content")
    if isinstance(content, str):
        out += [F.block_heading({"type": "text"}), content]
    for b in content if isinstance(content, list) else []:
        out += render_block(b, {}, None, None) if isinstance(b, dict) else [F.json_block(b)]
    if e["file_attachments"]:
        out.append(F.FILES_HEADING)
        out.append("\n".join(f"- {link(a.get('file_uuid'), a.get('file_name'))} · {F.fields(a, ('file_uuid', 'file_name'))}"
                             for a in e["file_attachments"]))
    out.append(F.EVENT_REST_NOTE)
    return "\n\n".join(out) + "\n"


children = {}
for m in msgs:
    children.setdefault(m["parent_message_uuid"], []).append(m)
for v in children.values():
    v.sort(key=lambda m: (m["created_at"], m["index"]))


def path_to(u):
    p = []
    while u in by:
        p.append(by[u])
        u = by[u]["parent_message_uuid"]
    return p[::-1]


leaf_uuid = convo["current_leaf_message_uuid"]
active = path_to(leaf_uuid)
where = {m["uuid"]: "transcript.md" for m in active}
branches = []
for leaf in sorted((m for m in msgs if not children.get(m["uuid"]) and m["uuid"] != leaf_uuid),
                   key=lambda m: m["created_at"]):
    seg = [m for m in path_to(leaf["uuid"]) if m["uuid"] not in where]
    if seg:
        for m in seg:
            where[m["uuid"]] = "branches.md"
        branches.append(seg)

# Each message event goes after the last active-branch message created at or before it.
notes_after = {}
for e in events:
    prior = [m for m in active if when(m["created_at"]) <= when(e["created_at"])]
    notes_after.setdefault(prior[-1]["uuid"] if prior else None, []).append(e)


def mlink(m, here):
    f = where[m["uuid"]]
    return f"[#{m['index']}]({'' if f == here else f}#m-{m['uuid']})"


def fork_notes(m, here):
    """At a message with several replies or edits, list where each one is rendered."""
    kids = children.get(m["uuid"]) or []
    if len(kids) < 2:
        return []
    items = [f"{mlink(k, here)} ({F.who(k)}, {k['created_at']}"
             + (", on the active branch" if where[k["uuid"]] == "transcript.md" else "") + ")" for k in kids]
    return [f"> This message has {len(kids)} versions of the next message: " + ", ".join(items) + "."]


def event_notes(key):
    return [F.event_note(e, session_records.recalled(e)) for e in notes_after.get(key, [])]


n_recalled = sum(1 for e in events if session_records.recalled(e))
head = [f"# {convo.get('name')}", "",
        f"Conversation `{convo['uuid']}`, https://claude.ai/chat/{convo['uuid']}", "",
        F.sources_line(export is not None, THINK is not None, len(manifest), os.path.exists(ev_path)), "",
        F.LEFT_OUT_NOTE, "",
        "The fields of the conversation in `conversation.json`, other than `chat_messages`:", "",
        F.json_block({k: v for k, v in convo.items() if k != "chat_messages"}), ""]
if export:
    head += ["The fields of the conversation in `conversation.export.json`, other than `chat_messages`:", "",
             F.json_block({k: v for k, v in export.items() if k != "chat_messages"}), ""]
with open(os.path.join(conv_dir, "transcript.md"), "w") as f:
    f.write("\n".join(head))
    f.write(f"\nThe active branch: {len(active)} of {len(msgs)} messages, from the first message to the current leaf. "
            f"The other {len(msgs) - len(active)} messages, from earlier edits and retries, are in [branches.md](branches.md).")
    if events:
        f.write(f" So are {len(events)} messages that reached the Code session from claude.ai and are missing from "
                f"claude.ai's tree; {n_recalled} of them were recalled.")
    f.write("\n\n")
    if notes_after.get(None):
        f.write("\n\n".join(event_notes(None)) + "\n\n")
    for m in active:
        f.write(render_message(m))
        notes = fork_notes(m, "transcript.md") + event_notes(m["uuid"])
        f.write(("\n" + "\n\n".join(notes) + "\n" if notes else "") + "\n")
with open(os.path.join(conv_dir, "branches.md"), "w") as f:
    f.write(f"# {convo.get('name')}: messages outside the active branch\n\n"
            f"{len(branches)} branches, {sum(len(s) for s in branches)} messages, in the order their last message was written. "
            "Each branch starts where it leaves a message already shown in [transcript.md](transcript.md) or earlier in this file.\n\n")
    for k, seg in enumerate(branches, 1):
        p = by.get(seg[0]["parent_message_uuid"])
        start = (f"after {mlink(p, 'branches.md')}" if p else "as a new first message")
        f.write(f"# Branch {k}\n\nStarts {start}; {len(seg)} messages.\n\n")
        for m in seg:
            f.write(render_message(m))
            notes = fork_notes(m, "branches.md")
            f.write(("\n" + "\n\n".join(notes) + "\n" if notes else "") + "\n")
    if eo.get(None):
        f.write(f"{F.EXPORT_ONLY_HEADING}\n\n")
        for em in eo[None]:
            parts = [F.export_only_note(em)]
            for b in em.get("content") or []:
                parts += render_block(b, {}, None, None)
            f.write("\n\n".join(parts) + "\n\n")
    if events:
        f.write(f"{F.EVENTS_HEADING}\n\n{len(events)} messages reached the Code session from claude.ai and are missing "
                f"from claude.ai's tree. {n_recalled} of them were recalled: the session answered a cancel_async_message "
                "request for each with cancelled: true. Each is written from its user event in session-events.jsonl.\n\n")
        for e in events:
            f.write(render_event(e) + "\n")
assert set(where) == set(by), "some messages were not rendered"
print("inputs:", F.sources_line(export is not None, THINK is not None, len(manifest), os.path.exists(ev_path)))
print("active", len(active), "branches", len(branches), "in branches", sum(len(s) for s in branches),
      "messages", len(msgs), "message events missing from the tree", len(events), "recalled", n_recalled)
