"""How a claude.ai message from the live tree is joined with its copy in the account export.

The live tree (conversation.json) gives the block order, the timestamps and the file uuids.
The export (conversation.export.json) adds the injected system prompts and the document
markers in human messages and, in a conversation whose tools run as Claude Code, the
SendUserMessage call behind each message Claude sent to the user; the live tree shows such a
message as a plain text block. render.py writes the joined blocks, verify.py checks them, and
session_thinking.py uses the SendUserMessage calls to find the tool call behind a text block.
"""
import json


def block_key(b):
    """The key that identifies one block in both copies of a message."""
    t = b.get("type")
    if t == "text":
        return (t, b.get("text") or "")
    if t in ("image", "document"):
        return (t, b.get("file_uuid"))
    if t == "tool_use":
        return (t, b.get("id"))
    if t == "tool_result":
        return (t, b.get("tool_use_id"))
    if t == "thinking":
        return (t, b.get("start_timestamp"))
    return (t, json.dumps({k: v for k, v in b.items() if v is not None}, sort_keys=True))


def sent_messages(live_msg, export_msg):
    """The export's SendUserMessage calls in this message, each shown as a text block in the
    live tree.

    Returns a dict from the message text to a list of (tool_use block, tool_result block or
    None) pairs, in export order; the same text sent twice gives two pairs. A call whose id is
    also a tool_use block in the live tree is left out, since the live tree shows that call
    itself."""
    if not export_msg:
        return {}
    live_ids = {b.get("id") for b in live_msg.get("content") or [] if b.get("type") == "tool_use"}
    blocks = export_msg.get("content") or []
    results = {b.get("tool_use_id"): b for b in blocks if b.get("type") == "tool_result"}
    out = {}
    for b in blocks:
        if b.get("type") == "tool_use" and b.get("name") == "SendUserMessage" and b.get("id") not in live_ids:
            out.setdefault((b.get("input") or {}).get("message"), []).append((b, results.get(b.get("id"))))
    return out


def sent_ids(sent):
    """The tool_use ids of the pairs in a sent_messages() result."""
    return {tu.get("id") for pairs in sent.values() for tu, _ in pairs}


def blocks_in_order(live_msg, export_msg):
    """The blocks to render for a message, in order.

    A human message follows the export's order when the export holds every live block, since
    the export places the document markers and injected prompts among them; the live block is
    used wherever both copies have one. Otherwise the live blocks come first, then the blocks
    only the export has, except the SendUserMessage calls and their results: those belong to
    the live text blocks (see sent_messages)."""
    live = live_msg.get("content") or []
    if not export_msg:
        return list(live)
    exb = export_msg.get("content") or []
    lmap = {block_key(b): b for b in live}
    if live_msg["sender"] == "human" and all(block_key(b) in {block_key(x) for x in exb} for b in live):
        return [lmap.get(block_key(b), b) for b in exb]
    skip = sent_ids(sent_messages(live_msg, export_msg))
    extra = [b for b in exb if block_key(b) not in lmap
             and b.get("id") not in skip and b.get("tool_use_id") not in skip]
    return list(live) + extra


# The export's message-level "text" field repeats the message's text blocks and writes this
# fenced line in place of each other block.
EXPORT_PLACEHOLDER = "\n```\nThis block is not supported on your current device yet.\n```\n"


def export_text_rest(export_msg):
    """The part of the export's message-level "text" field that is neither one of the
    message's text blocks nor EXPORT_PLACEHOLDER, without the newlines at its start and end."""
    rest = (export_msg or {}).get("text") or ""
    for b in (export_msg or {}).get("content") or []:
        if b.get("type") == "text" and b.get("text"):
            rest = rest.replace(b["text"], "", 1)
    return rest.replace(EXPORT_PLACEHOLDER, "").strip("\n")


def export_only(live_msgs, export):
    """The messages only the export has, by the uuid of the live message that holds the same
    tool result (the export stores some tool results as messages of their own). When the
    results of such a message are not all held by one live message, it is listed under None."""
    if not export:
        return {}
    live_uuids = {m["uuid"] for m in live_msgs}
    holder = {b.get("tool_use_id"): m["uuid"] for m in live_msgs for b in m.get("content") or []
              if b.get("type") == "tool_result"}
    out = {}
    for em in export["chat_messages"]:
        if em["uuid"] in live_uuids:
            continue
        hs = {holder.get(b.get("tool_use_id")) for b in em.get("content") or []}
        out.setdefault(hs.pop() if len(hs) == 1 else None, []).append(em)
    return out
