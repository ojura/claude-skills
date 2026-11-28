"""Check that every piece of content in the live tree and the export appears in the rendered Markdown.

usage: python3 -I verify.py <conv_dir>
"""
import sys, os, json, collections

d = sys.argv[1]
live = json.load(open(os.path.join(d, "conversation.json")))
ep = os.path.join(d, "conversation.export.json")
ex = json.load(open(ep)) if os.path.exists(ep) else {"chat_messages": []}
man = json.load(open(os.path.join(d, "files", "manifest.json")))
tp = os.path.join(d, "thinking.json")
THINK = json.load(open(tp)) if os.path.exists(tp) else {}
out = open(os.path.join(d, "transcript.md"), newline="").read() + open(os.path.join(d, "branches.md"), newline="").read()
sections = {}
parts = out.split('<a id="m-')
for part in parts[1:]:
    sections[part[:36]] = part
cur = ""
ok, bad = collections.Counter(), collections.Counter()
examples = []


def need(kind, s):
    if not s:
        return
    if s in cur:
        ok[kind] += 1
    else:
        bad[kind] += 1
        if len(examples) < 15:
            examples.append((kind, s[:160]))


def field(kind, v):
    if isinstance(v, str) and ("\n" in v or len(v) > 160):
        need(kind, v)
    elif isinstance(v, (str, int, float, bool)) and v is not None:
        need(kind, json.dumps(v, ensure_ascii=False))
    elif isinstance(v, (list, dict)):
        need(kind, json.dumps(v, ensure_ascii=False, indent=2).replace("\n", "\n  "))


def check_block(b):
    t = b.get("type")
    if t == "text":
        need("text", b.get("text"))
    elif t == "thinking":
        for s in b.get("summaries") or []:
            need("thinking summary", "- " + (s.get("summary") or ""))
        need("thinking text", b.get("thinking"))
    elif t == "tool_use":
        need("tool_use id", b.get("id"))
        for k, v in (b.get("input") or {}).items():
            if b.get("name") == "SendUserMessage" and k == "message":
                need("tool_use input", v)  # rendered as the message's text
            else:
                field("tool_use input", v)
    elif t == "tool_result":
        need("tool_result id", b.get("tool_use_id"))
        c = b.get("content")
        for it in (c if isinstance(c, list) else [{"type": "text", "text": c}]):
            if it.get("type") == "text":
                need("tool_result text", it.get("text"))
            elif it.get("file_uuid"):
                need("tool_result image", man[it["file_uuid"]]["local"].replace(" ", "%20"))
        for dd in b.get("file_deliveries") or []:
            need("delivery", man[dd["file_uuid"]]["local"].replace(" ", "%20"))
        if b.get("meta"):
            need("meta", json.dumps(b["meta"], ensure_ascii=False))
    elif t == "image":
        need("image", man[b["file_uuid"]]["local"].replace(" ", "%20"))
    elif t == "injected_prompt_block":
        need("injected prompt", b.get("prompt"))
    elif t == "document":
        need("document", b.get("file_uuid") if b.get("file_uuid") not in man else man[b["file_uuid"]]["local"].replace(" ", "%20"))
    else:
        bad["unknown type " + str(t)] += 1


for m in live["chat_messages"]:
    cur = sections.get(m["uuid"], "")
    ok["message section"] += bool(cur)
    k = 0
    for b in m.get("content") or []:
        check_block(b)
        if b.get("type") == "thinking":
            t = THINK.get(f"{m['uuid']}:{k}")
            k += 1
            if t:
                if not t.get("same_as_summaries"):
                    need("thinking text from the session events", t.get("thinking"))
                need("thinking signature from the session events", t.get("signature"))
    for f in m.get("files") or []:
        need("message file", man[f["file_uuid"]]["local"].replace(" ", "%20"))
    for a in m.get("attachments") or []:
        need("pasted text", a.get("extracted_content"))
holder = {}
for m in live["chat_messages"]:
    for b in m.get("content") or []:
        if b.get("type") == "tool_result":
            holder[b["tool_use_id"]] = m["uuid"]
for m in ex["chat_messages"]:
    for b in m.get("content") or []:
        u = m["uuid"] if m["uuid"] in sections else holder.get(b.get("tool_use_id"), "")
        cur = sections.get(u, "")
        check_block(b)
print("present:", dict(ok))
print("missing:", dict(bad))
for e in examples:
    print("MISSING", e)
