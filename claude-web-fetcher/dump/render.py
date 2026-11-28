"""Render a fetched claude.ai conversation to Markdown, every block in full.

usage: python3 -I render.py <conv_dir>

<conv_dir> holds conversation.json (live tree), conversation.export.json (the same
conversation from the account export, optional) and files/manifest.json (files.py).
The live tree gives the order of blocks, the active leaf and the file uuids. The export
adds the injected system prompts, the document markers in human messages and the
SendUserMessage tool call behind each message Claude sent.

Writes transcript.md (active branch) and branches.md (every other message).
"""
import sys, os, json, re

conv_dir = sys.argv[1]
convo = json.load(open(os.path.join(conv_dir, "conversation.json")))
exp_path = os.path.join(conv_dir, "conversation.export.json")
export = json.load(open(exp_path)) if os.path.exists(exp_path) else {"chat_messages": []}
manifest = json.load(open(os.path.join(conv_dir, "files", "manifest.json")))
msgs = convo["chat_messages"]
by = {m["uuid"]: m for m in msgs}
ex_by = {m["uuid"]: m for m in export["chat_messages"]}
attachments = {a["id"]: a for m in msgs for a in m.get("attachments") or []}
tp = os.path.join(conv_dir, "thinking.json")
THINK = json.load(open(tp)) if os.path.exists(tp) else {}   # session_thinking.py


def fence(text, info=""):
    """A fenced block longer than any backtick run inside the text."""
    runs = re.findall(r"`+", text)
    n = max([3] + [len(r) + 1 for r in runs])
    return "`" * n + info + "\n" + text + "\n" + "`" * n


LANG = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".ts": "typescript",
        ".sh": "bash", ".md": "markdown", ".tex": "latex", ".html": "html", ".css": "css",
        ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".xml": "xml",
        ".svg": "xml", ".ps1": "powershell"}


def lang_for(p):
    return LANG.get(os.path.splitext(p or "")[1].lower(), "")


def link(fid, label=None, image=False):
    e = manifest.get(fid)
    if not e:
        return f"`{label or fid}` (file {fid}, not downloaded)"
    target = e["local"].replace(" ", "%20")
    text = label or os.path.basename(e["local"])
    return f"![{text}]({target})" if image else f"[{text}]({target})"


def ts(s):
    return (s or "").replace("T", " ")[:19]


def anchor(uuid):
    return f'<a id="m-{uuid}"></a>'


def render_input(inp):
    """Short fields as one JSON block; each multi-line or long string as its own block."""
    if not isinstance(inp, dict):
        return [fence(json.dumps(inp, ensure_ascii=False, indent=2), "json")]
    out, simple, long = [], {}, []
    hint = inp.get("file_path") or inp.get("path") or ""
    for k, v in inp.items():
        if isinstance(v, str) and ("\n" in v or len(v) > 160):
            lang = "bash" if k == "command" else lang_for(hint) if k in ("content", "old_string", "new_string") else ""
            long.append((k, v, lang))
        else:
            simple[k] = v
    if simple:
        out.append(fence(json.dumps(simple, ensure_ascii=False, indent=2), "json"))
    for k, v, lang in long:
        out.append(f"`{k}`:")
        out.append(fence(v, lang))
    return out


def render_result_items(items):
    out = []
    if isinstance(items, str):
        return [fence(items)]
    for it in items or []:
        if isinstance(it, dict) and it.get("type") == "text":
            out.append(fence(it.get("text") or ""))
        elif isinstance(it, dict) and it.get("type") == "image" and it.get("file_uuid"):
            out.append(link(it["file_uuid"], image=True))
        else:
            out.append(fence(json.dumps(it, ensure_ascii=False, indent=2), "json"))
    return out


def render_block(b, sent):
    """One content block. `sent` maps a message text to the export's (SendUserMessage
    tool_use, tool_result) pair for it; used entries are removed."""
    t = b.get("type")
    out = []
    if t == "text":
        txt = b.get("text") or ""
        out.append(txt)
        if txt in sent:
            tu, tr = sent.pop(txt)
            extras = {k: v for k, v in (tu.get("input") or {}).items() if k != "message"}
            out.append(f"_Sent with `{tu['name']}` `{tu['id']}`"
                       + (", other input " + json.dumps(extras, ensure_ascii=False) if extras else "") + "._")
            if tr is not None:
                out.append("Result:")
                out += render_result_items(tr.get("content"))
    elif t == "thinking":
        flags = [f for f in ("cut_off", "truncated", "hidden", "thinking_hidden") if b.get(f)]
        out.append(f"**Thinking** {ts(b.get('start_timestamp'))[11:]} to {ts(b.get('stop_timestamp'))[11:]}"
                   + (f" ({', '.join(flags)})" if flags else ""))
        if b.get("summaries"):
            out.append("\n".join("- " + (s.get("summary") or "") for s in b["summaries"]))
        ev = b.get("_event")
        how = (f", matched by time ({ev['seconds_apart']} s apart)" if ev and ev.get("matched_by") == "time" else "")
        if b.get("thinking"):
            if ev:
                out.append(f"_Text from the Code session's event {ev['sequence_num']}{how}._")
            out.append(fence(b["thinking"]))
        elif ev and ev.get("same_as_summaries"):
            out.append(f"_The Code session's event {ev['sequence_num']}{how} holds these summary lines as the thinking text, "
                       "followed by \u2026; the reasoning itself exists only encrypted in the signature._")
        elif ev:
            out.append(f"_Empty in claude.ai and in the Code session's event {ev['sequence_num']}{how}; only the signature exists._")
        elif THINK:
            out.append("_Empty in claude.ai, and the Code session's events hold no matching block._")
        else:
            out.append("_claude.ai returns this block's thinking text empty, in the live read and in the export._")
        if ev and ev.get("signature"):
            out.append(f"<details><summary>signature ({len(ev['signature'])} characters)</summary>\n\n"
                       + fence(ev["signature"]) + "\n\n</details>")
    elif t == "tool_use":
        extra = [f"{k}: {b[k]}" for k in ("message", "tool_origin", "integration_name", "hidden_in_chat")
                 if b.get(k) and not (k == "integration_name" and b[k] == "Claude Code")]
        out.append(f"**Tool call** `{b.get('name')}` `{b.get('id')}` at {ts(b.get('start_timestamp'))[11:]}"
                   + (" (" + "; ".join(str(x) for x in extra) + ")" if extra else ""))
        out += render_input(b.get("input"))
    elif t == "tool_result":
        info = ["error" if b.get("is_error") else "ok"]
        if b.get("meta"):
            info.append("meta " + json.dumps(b["meta"], ensure_ascii=False))
        if b.get("tool_origin"):
            info.append(f"tool_origin: {b['tool_origin']}")
        out.append(f"**Result** `{b.get('name')}` `{b.get('tool_use_id')}` ({'; '.join(info)})")
        out += render_result_items(b.get("content"))
        for d in b.get("file_deliveries") or []:
            out.append(f"- delivered `{d.get('path')}`: {link(d.get('file_uuid'))}")
    elif t == "image":
        out.append(link(b.get("file_uuid"), image=True))
    elif t == "document":
        fid = b.get("file_uuid")
        title =b.get("title") or (attachments.get(fid) or {}).get("file_name") or ""
        if fid in manifest:
            out.append(f"**Document** {link(fid, title or None)}")
        elif fid in attachments:
            out.append(f"**Document** pasted text `{fid}` (its full text is under Pasted text below)")
        else:
            out.append(f"**Document** `{title}` `{fid}` (not downloaded)")
    elif t == "injected_prompt_block":
        opts = {k: b.get(k) for k in ("injection_source", "initial_turn_only", "skip_on_truncated_continuation")}
        out.append("**Injected prompt** (from the export) " + json.dumps(opts))
        out.append(fence(b.get("prompt") or ""))
    else:
        out.append(f"**Block** `{t}`")
        out.append(fence(json.dumps(b, ensure_ascii=False, indent=2), "json"))
    return out


def sent_map(m, ex):
    """The export's SendUserMessage calls in this message that the live read shows as text."""
    if not ex:
        return {}
    live_ids = {b.get("id") for b in m.get("content") or [] if b.get("type") == "tool_use"}
    blocks = ex.get("content") or []
    results = {b.get("tool_use_id"): b for b in blocks if b.get("type") == "tool_result"}
    out = {}
    for b in blocks:
        if b.get("type") == "tool_use" and b.get("id") not in live_ids and b.get("name") == "SendUserMessage":
            out[(b.get("input") or {}).get("message")] = (b, results.get(b["id"]))
    return out


def bkey(b):
    t = b.get("type")
    if t == "text":
        return (t, b.get("text") or "")
    if t == "image" or t == "document":
        return (t, b.get("file_uuid"))
    if t == "tool_use":
        return (t, b.get("id"))
    if t == "tool_result":
        return (t, b.get("tool_use_id"))
    if t == "thinking":
        return (t, b.get("start_timestamp"))
    return (t, json.dumps({k: v for k, v in b.items() if v is not None}, sort_keys=True))


def blocks_for(m, ex, sent):
    """The blocks to render, in order. A human message follows the export's order when the
    export holds every live block, since it places the document markers and injected
    prompts among them. Otherwise the live blocks come first, then the export-only blocks
    other than the SendUserMessage calls, which annotate the live text instead."""
    live = m.get("content") or []
    if not ex:
        return live
    exb = ex.get("content") or []
    lmap = {bkey(b): b for b in live}
    if m["sender"] == "human" and all(bkey(b) in {bkey(x) for x in exb} for b in live):
        return [lmap.get(bkey(b), b) for b in exb]
    sent_ids = {tu["id"] for tu, _ in sent.values()}
    extra = [b for b in exb if bkey(b) not in lmap
             and b.get("id") not in sent_ids and b.get("tool_use_id") not in sent_ids]
    return live + extra


def render_message(m, notes=()):
    ex = ex_by.get(m["uuid"])
    who = "User" if m["sender"] == "human" else "Claude"
    out = [anchor(m["uuid"]), f"## #{m['index']} {who} · {ts(m['created_at'])} UTC"]
    meta = [f"uuid `{m['uuid']}`", f"parent `{m['parent_message_uuid']}`"]
    for k in ("stop_reason", "input_mode"):
        if m.get(k):
            meta.append(f"{k} `{m[k]}`")
    if m.get("chat_feedback"):
        meta.append("feedback " + json.dumps(m["chat_feedback"]))
    if ex is None:
        meta.append("not in the export")
    out.append(" · ".join(meta))
    out += list(notes)
    sent = sent_map(m, ex)
    k = 0
    for b in blocks_for(m, ex, sent):
        if b.get("type") == "thinking":
            t = THINK.get(f"{m['uuid']}:{k}")
            k += 1
            if t:
                text = "" if t.get("same_as_summaries") else t["thinking"]
                b = {**b, "thinking": b.get("thinking") or text, "_event": t}
        out += render_block(b, sent)
    for txt, (tu, tr) in sent.items():
        out.append("**Message sent with SendUserMessage** (from the export; the live read does not show it)")
        out += render_input(tu.get("input"))
        if tr is not None:
            out += render_result_items(tr.get("content"))
    if m.get("files"):
        out.append("**Files on this message:**")
        out.append("\n".join(f"- {link(f.get('file_uuid'), f.get('file_name'))}" for f in m["files"]))
    for a in m.get("attachments") or []:
        out.append(f"**Pasted text** `{a.get('file_name') or a.get('id')}` ({a.get('file_type')}, {a.get('file_size')} bytes)")
        out.append(fence(a.get("extracted_content") or ""))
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


def mlink(m, here):
    f = where[m["uuid"]]
    return f"[#{m['index']}]({'' if f == here else f}#m-{m['uuid']})"


def fork_notes(m, here):
    """At a message with several replies or edits, list where each one is rendered."""
    kids = children.get(m["uuid"]) or []
    if len(kids) < 2:
        return []
    items = [f"{mlink(k, here)} ({'User' if k['sender'] == 'human' else 'Claude'}, {ts(k['created_at'])}"
             + (", on the active branch" if where[k["uuid"]] == "transcript.md" else "") + ")" for k in kids]
    return [f"> This message has {len(kids)} versions of the next message: " + ", ".join(items) + "."]


roots = [m for m in msgs if m["parent_message_uuid"] not in by]
head = [f"# {convo.get('name')}", "",
        f"Conversation `{convo['uuid']}`, https://claude.ai/chat/{convo['uuid']}  ",
        f"Model `{convo.get('model')}`, created {ts(convo.get('created_at'))} UTC, updated {ts(convo.get('updated_at'))} UTC  ",
        f"Settings: `{json.dumps(convo.get('settings'))}`", ""]
with open(os.path.join(conv_dir, "transcript.md"), "w") as f:
    f.write("\n".join(head))
    f.write(f"\nThe active branch: {len(active)} of {len(msgs)} messages, from the first message to the current leaf. "
            f"The other {len(msgs) - len(active)} messages, from earlier edits and retries, are in [branches.md](branches.md).\n\n")
    for m in active:
        f.write(render_message(m))
        f.write("\n".join(fork_notes(m, "transcript.md")) + "\n\n")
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
            f.write("\n".join(fork_notes(m, "branches.md")) + "\n\n")
assert set(where) == set(by), "some messages were not rendered"
print("active", len(active), "branches", len(branches), "in branches", sum(len(s) for s in branches),
      "roots", len(roots), "messages", len(msgs))
