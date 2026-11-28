"""Check transcript.md and branches.md against the sources read by render.py.

usage: python3 -I verify.py <conv_dir>

Lists every mismatch and exits with status 1 if there is one, otherwise 0. It checks:

- the header: the line that states the inputs matches the inputs present in <conv_dir>, and
  the conversation's fields from conversation.json and the export are written in full;
- where each message is: every message of the live tree has exactly one section, transcript.md
  holds the active branch in order from the first message to the current leaf, and in
  branches.md each message directly follows its parent within its branch, while a branch's
  first message follows a message written earlier;
- each section: the message heading and the field line, then every block given by
  export_join.blocks_in_order, in that order. Each block is found by its heading line,
  and its content must be inside its own part of the section: the text, the thinking
  summaries, the thinking event's text and signature from thinking.json, every tool input
  field, every tool result item, image and file links, deliveries, documents and injected
  prompts. After the blocks come the SendUserMessage calls missing from the live tree, the
  part of the export's text field beyond its blocks, the message's files and pasted texts,
  and the links to every version of the next message where there are several;
- that every field of a message or block (other than the ones written as content) is in its
  heading line; this checks markdown_format's line builders as well as the output;
- that the join keeps every block: every live block and every export block is rendered, is a
  SendUserMessage call or result, or belongs to a message only the export has, whose
  content must be in the section of the message holding the same tool result;
- the message events whose claude.ai message is missing from the tree (session_records.py), when
  session-events.jsonl is present: each in branches.md with its fields and content, and the
  line pointing to it in transcript.md, after the right message.

A file missing from files/manifest.json is listed; where it would be linked, the Markdown must
say that it is not downloaded.
"""
import sys, os, json, re, datetime, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import markdown_format as F
import thinking_key
import session_records
from export_join import blocks_in_order, block_key, sent_messages, export_text_rest, export_only

d = sys.argv[1]
live = json.load(open(os.path.join(d, "conversation.json")))
ep = os.path.join(d, "conversation.export.json")
export = json.load(open(ep)) if os.path.exists(ep) else None
man = json.load(open(os.path.join(d, "files", "manifest.json")))
tp = os.path.join(d, "thinking.json")
THINK = json.load(open(tp)) if os.path.exists(tp) else None
ev_path = os.path.join(d, "session-events.jsonl")
msgs = live["chat_messages"]
by = {m["uuid"]: m for m in msgs}
ex_by = {m["uuid"]: m for m in export["chat_messages"]} if export else {}
attachments = {a["id"]: a for m in msgs for a in m.get("attachments") or []}
eo = export_only(msgs, export)
events, first_event_at = session_records.load(ev_path, set(by)) if os.path.exists(ev_path) else ([], None)
inputs = F.sources_line(export is not None, THINK is not None, len(man), os.path.exists(ev_path))
print("inputs:", inputs)

# A mismatch line shows this many characters of the missing string; its location (file,
# message index and block number) identifies the string in full.
SHOWN = 200
problems = []
checked = collections.Counter()
not_downloaded = set()


def bad(kind, where, detail=""):
    problems.append((kind, where, detail))


def need(kind, where, s, region):
    if s is None:
        return
    checked[kind] += 1
    if s not in region:
        bad(kind + " missing", where, s[:SHOWN])


def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


ANCHOR = re.compile(r'^<a id="([me])-([0-9a-f-]+)"></a>$')
BRANCH = re.compile(r"^# Branch (\d+)$")


def parse(name):
    """Split a Markdown file into its header and sections. A section starts at an anchor line
    and records the number of the "# Branch" heading above it."""
    text = open(os.path.join(d, name), newline="").read()
    lines = text.split("\n")
    head, secs, branch = [], [], None
    for ln in lines:
        a = ANCHOR.match(ln)
        b = BRANCH.match(ln)
        if b:
            branch = int(b.group(1))
        if ln == F.EVENTS_HEADING:
            branch = "events"
        if a:
            secs.append({"kind": a.group(1), "uuid": a.group(2), "lines": [ln], "branch": branch, "file": name})
        elif secs:
            secs[-1]["lines"].append(ln)
        else:
            head.append(ln)
    return head, secs


t_head, t_secs = parse("transcript.md")
b_head, b_secs = parse("branches.md")

# --- header ---
head_text = "\n".join(t_head)
if inputs not in t_head:
    found = [ln for ln in t_head if ln.startswith("Rendered from")]
    bad("inputs line differs from the inputs present", "transcript.md header",
        f"present: {inputs} | written: {found[0] if found else '(line missing)'}")
need("conversation fields", "transcript.md header",
     F.json_block({k: v for k, v in live.items() if k != "chat_messages"}), head_text)
if export:
    need("export conversation fields", "transcript.md header",
         F.json_block({k: v for k, v in export.items() if k != "chat_messages"}), head_text)

# --- where each message is ---
count = collections.Counter(s["uuid"] for s in t_secs + b_secs if s["kind"] == "m")
for u in by:
    if count[u] != 1:
        bad("message section count", f"#{by[u]['index']}", f"{count[u]} sections")
for u in count:
    if u not in by:
        bad("section for a message the tree lacks", u)
path, u = [], live["current_leaf_message_uuid"]
while u in by:
    path.append(u)
    u = by[u]["parent_message_uuid"]
path.reverse()
got = [s["uuid"] for s in t_secs if s["kind"] == "m"]
if got != path:
    i = next((i for i, (a, b) in enumerate(zip(got, path)) if a != b), min(len(got), len(path)))
    bad("active branch order in transcript.md", f"position {i}",
        f"{len(got)} sections, {len(path)} messages on the active branch; first difference at position {i}")
written = set(got)
prev = None
for s in b_secs:
    if s["kind"] != "m":
        continue
    m = by.get(s["uuid"])
    if m is None:
        continue
    if m["uuid"] in path:
        bad("active-branch message in branches.md", f"#{m['index']}")
    if not isinstance(s["branch"], int):
        bad("message section outside a branch in branches.md", f"#{m['index']}")
    p = m["parent_message_uuid"]
    if prev is not None and prev["branch"] == s["branch"]:
        if p != prev["uuid"]:
            bad("message does not follow its parent within its branch", f"#{m['index']}")
    elif p in by and p not in written:
        bad("branch starts at a message not written before it", f"#{m['index']}")
    written.add(m["uuid"])
    prev = s


# --- sections ---
def expect_file(fid, region, where, kind):
    e = man.get(fid)
    if e:
        need(kind, where, f"]({F.link_target(e['local'])}) ({F.fields(e, F.MANIFEST_ELSEWHERE)})", region)
    else:
        not_downloaded.add(fid)
        need(kind + " (not-downloaded note)", where, F.not_downloaded_mark(fid), region)


def check_input(inp, region, where):
    if not isinstance(inp, dict):
        need("tool input", where, F.json_block(inp), region)
        return
    simple = {k: v for k, v in inp.items() if not F.own_block(v)}
    if simple or not inp:
        need("tool input fields", where, F.json_block(simple), region)
    for k, v in inp.items():
        if F.own_block(v):
            need("tool input block", where, f"`{k}`:\n\n" + F.fence(v, F.input_lang(k, inp)), region)


def check_result(tr, region, where, heading=True):
    if heading:
        need("result heading", where, F.block_heading(tr), region)
    c = tr.get("content")
    for it in ([{"type": "text", "text": c}] if isinstance(c, str) else c or []):
        if isinstance(it, dict) and it.get("type") == "text":
            need("tool result text", where, F.fence(it.get("text") or ""), region)
        elif isinstance(it, dict) and it.get("type") == "image" and it.get("file_uuid"):
            expect_file(it["file_uuid"], region, where, "tool result image")
            if F.result_item_line(it):
                need("tool result image fields", where, F.result_item_line(it), region)
        else:
            need("tool result item", where, F.json_block(it), region)
    for dd in tr.get("file_deliveries") or []:
        expect_file(dd.get("file_uuid"), region, where, "delivery")
        need("delivery path", where, f"`{dd.get('path')}`", region)


def check_fields_in_heading(b, heading_line, where):
    """Every field assigned to the heading line by markdown_format must be in it, so that a
    line builder that drops a field is caught as well as an edited line."""
    word, skip = F.BLOCK_HEAD.get(b.get("type"), (None, ("type",)))
    for k, v in b.items():
        if k not in skip and F.shown(v):
            checked["heading field"] += 1
            if f"{k} {F.value(v)}" not in heading_line:
                bad("field missing from a heading line", where, f"{k} {F.value(v)}"[:SHOWN])
    for k in ("name", "id", "tool_use_id", "file_uuid"):
        if b.get(k) and f"`{b[k]}`" not in heading_line:
            bad("identifier missing from a heading line", where, f"{k} {b[k]}")
    if b.get("type") == "tool_result" and (" · error" in heading_line) != bool(b.get("is_error")):
        bad("result status differs", where, heading_line[:SHOWN])


def check_thinking(m, b, k, region, where):
    if b.get("summaries"):
        need("thinking summaries", where, "\n".join("- " + (s.get("summary") or "") for s in b["summaries"]), region)
    if b.get("thinking"):
        need("thinking text", where, F.fence(b["thinking"]), region)
    exb = {block_key(x): x for x in (ex_by.get((m or {}).get("uuid")) or {}).get("content") or []}.get(block_key(b))
    if exb and exb.get("signature"):
        need("export thinking signature", where, F.fence(exb["signature"]), region)
    if exb and exb.get("thinking") and exb["thinking"] != b.get("thinking"):
        need("export thinking text", where, F.fence(exb["thinking"]), region)
    if THINK is None or k is None:
        return
    t = THINK.get(thinking_key.make(m["uuid"], k))
    if t is None:
        need("unmatched thinking note", where, "did not match this block to a thinking event", region)
        return
    need("thinking event number", where, f"event {t['sequence_num']}", region)
    if t.get("matched_by") == "time":
        need("thinking time match", where, f"{t['seconds_apart']} s apart", region)
    if t.get("thinking") and not t.get("same_as_summaries"):
        need("thinking event text", where, F.fence(t["thinking"]), region)
    if t.get("signature"):
        need("thinking signature", where, F.fence(t["signature"]), region)
    else:
        need("empty signature note", where, "signature is empty", region)


def check_block(m, b, k, region, where, sent, export_copy=False):
    """Check the content of block b in region, the lines after its heading. export_copy is set
    for a block of a message only the export has; it is checked by content alone."""
    t = b.get("type")
    if t == "text":
        if b.get("text"):
            need("text", where, b["text"], region)
        if sent.get(b.get("text") or ""):
            tu, tr = sent[b["text"]].pop(0)
            need("SendUserMessage note", where, F.sent_note(tu), region)
            if tr is not None:
                check_result(tr, region, where)
    elif t == "thinking":
        check_thinking(m, b, k, region, where)
    elif t == "tool_use":
        check_input(b.get("input"), region, where)
    elif t == "tool_result":
        # The heading of a rendered result was found by its line already; region starts after it.
        check_result(b, region, where, heading=False)
    elif t == "image":
        expect_file(b.get("file_uuid"), region, where, "image")
    elif t == "document":
        fid = b.get("file_uuid")
        if fid in man or fid not in attachments:
            expect_file(fid, region, where, "document")
        else:
            need("pasted-text document", where, f"Pasted text `{fid}`", region)
    elif t == "injected_prompt_block":
        need("injected prompt", where, F.fence(b.get("prompt") or ""), region)
    else:
        need("other block", where, F.json_block(b), region)


children = collections.defaultdict(list)
for m in msgs:
    children[m["parent_message_uuid"]].append(m)


def check_message(m, sec):
    L = sec["lines"]
    where = f"{sec['file']} #{m['index']}"
    ex = ex_by.get(m["uuid"])
    nonempty = [i for i, ln in enumerate(L) if ln.strip()]
    hi, mi = (nonempty + [None, None])[1:3]
    heading = F.message_heading(m)
    if hi is None or L[hi] != heading:
        bad("message heading differs", where, f"expected {heading} | found {L[hi] if hi is not None else ''}"[:2 * SHOWN])
    meta = F.message_meta(m, ex, export is not None)
    if mi is None or L[mi] != meta:
        bad("message field line differs", where, f"expected {meta[:SHOWN]} | found {(L[mi] if mi is not None else '')[:SHOWN]}")
    for k, v in m.items():
        if k not in F.MESSAGE_ELSEWHERE and F.shown(v) and f"{k} {F.value(v)}" not in meta:
            bad("field missing from a message field line", where, k)
    blocks = blocks_in_order(m, ex)
    # The join must keep every live block.
    ids = {id(b) for b in blocks}
    for b in m.get("content") or []:
        if id(b) not in ids:
            bad("live block left out by the join", where, json.dumps(block_key(b))[:SHOWN])
    k_of = {id(b): k for k, b in enumerate(b for b in m.get("content") or [] if b.get("type") == "thinking")}
    cur = (mi or 0) + 1
    pos = []
    for n, b in enumerate(blocks):
        h = F.block_heading(b)
        checked["block heading"] += 1
        try:
            j = L.index(h, cur)
        except ValueError:
            bad("block heading missing, changed or out of order", f"{where} block {n}", h[:SHOWN])
            pos.append(None)
            continue
        pos.append(j)
        cur = j + 1
        check_fields_in_heading(b, h, f"{where} block {n}")
    sent = sent_messages(m, ex)
    for n, (b, j) in enumerate(zip(blocks, pos)):
        if j is None:
            continue
        nxt = next((x for x in pos[n + 1:] if x is not None), len(L))
        check_block(m, b, k_of.get(id(b)), "\n".join(L[j + 1:nxt]), f"{where} block {n}", sent)
    tail = "\n".join(L[cur:])
    for pairs in sent.values():
        for tu, tr in pairs:
            need("SendUserMessage call the live tree does not show", where, F.SENT_ONLY_HEADING, tail)
            check_input(tu.get("input"), tail, where)
            if tr is not None:
                check_result(tr, tail, where)
    rest = export_text_rest(ex)
    if rest:
        need("export text beyond its blocks", where, F.EXPORT_TEXT_HEADING + "\n\n" + F.fence(rest), tail)
    for f in m.get("files") or []:
        expect_file(f.get("file_uuid"), tail, where, "message file")
        if F.file_line(f):
            need("message file fields", where, F.file_line(f), tail)
    for a in m.get("attachments") or []:
        need("pasted text", where, F.pasted_heading(a) + "\n\n" + F.fence(a.get("extracted_content") or ""), tail)
    for em in eo.get(m["uuid"], []):
        need("export-only message", where, F.export_only_note(em), tail)
        for b in em.get("content") or []:
            check_block(m, b, None, "\n".join(L), f"{where}, export-only message {em['uuid'][:8]}", {}, export_copy=True)
    kids = children.get(m["uuid"]) or []
    if len(kids) > 1:
        for kid in kids:
            need("link to a version of the next message", where, f"#m-{kid['uuid']})", tail)


secs = {}
for s in t_secs + b_secs:
    if s["kind"] == "m" and s["uuid"] in by:
        secs.setdefault(s["uuid"], s)
for u, s in secs.items():
    check_message(by[u], s)

# --- export blocks that the join does not render ---
for em in (export or {}).get("chat_messages") or []:
    if em["uuid"] in by:
        m = by[em["uuid"]]
        keys = {block_key(b) for b in blocks_in_order(m, em)}
        sids = {tu.get("id") for pairs in sent_messages(m, em).values() for tu, _ in pairs}
        for b in em.get("content") or []:
            if block_key(b) not in keys and b.get("id") not in sids and b.get("tool_use_id") not in sids:
                bad("export block left out", f"#{m['index']}", json.dumps(block_key(b))[:SHOWN])
b_text = open(os.path.join(d, "branches.md"), newline="").read()
for em in eo.get(None, []):
    where = f"export-only message {em['uuid']}"
    i = b_text.find(F.EXPORT_ONLY_HEADING)
    region = b_text[i:] if i >= 0 else ""
    need("export-only message", where, F.export_only_note(em), region)
    for b in em.get("content") or []:
        check_block(None, b, None, region, where, {}, export_copy=True)

# --- message events missing from claude.ai's tree ---
ev_secs = {s["uuid"]: s for s in b_secs if s["kind"] == "e"}
for s in t_secs + b_secs:
    if s["kind"] == "e" and s["branch"] != "events":
        bad("message event section outside its part of branches.md", s["uuid"])
t_lines = [(s, ln) for s in t_secs for ln in s["lines"]] + [(None, ln) for ln in t_head]
for e in events:
    where = f"message event {e['sequence_num']}"
    s = ev_secs.get(e["uuid"])
    if s is None:
        bad("message event missing from branches.md", where)
        continue
    text = "\n".join(s["lines"])
    for kind, line in (("event heading", F.event_heading(e)), ("event fields", F.event_meta(e)),
                       ("event recall line", F.recall_line(e))):
        need(kind, where, "\n" + line + "\n", "\n" + text + "\n")
    c = e.get("content")
    for b in ([{"type": "text", "text": c}] if isinstance(c, str) else c or []):
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
            need("event text", where, b["text"], text)
        elif isinstance(b, dict) and b.get("type") != "text":
            need("event block", where, F.block_heading(b), text)
    for a in e["file_attachments"]:
        expect_file(a.get("file_uuid"), text, where, "event file")
    note = F.event_note(e, session_records.recalled(e))
    holders = [sec for sec, ln in t_lines if ln == note]
    prior = [u for u in path if when(by[u]["created_at"]) <= when(e["created_at"])]
    want = prior[-1] if prior else None
    checked["event pointer"] += 1
    if len(holders) != 1 or (holders[0]["uuid"] if holders[0] else None) != want:
        bad("pointer to the message event in transcript.md missing or misplaced", where,
            f"{len(holders)} found; expected after #{by[want]['index'] if want else 'the header'}")
for u in ev_secs:
    if u not in {e["uuid"] for e in events}:
        bad("message event section for an event the stream lacks", u)

# --- thinking.json keys ---
if THINK is not None:
    for key in THINK:
        mu, k = thinking_key.parse(key)
        n = sum(1 for b in (by.get(mu) or {}).get("content") or [] if b.get("type") == "thinking")
        if k >= n:
            bad("thinking.json key refers to a block the tree lacks", key)

print("checked:", dict(sorted(checked.items())))
if not_downloaded:
    print(f"files not in files/manifest.json, marked as not downloaded: {len(not_downloaded)}")
    for fid in sorted(not_downloaded):
        print("  NOT DOWNLOADED", fid)
if problems:
    kinds = collections.Counter(k for k, _, _ in problems)
    print(f"MISMATCHES: {len(problems)}")
    for k, v in kinds.most_common():
        print(f"  {v:7d}  {k}")
    for k, w, detail in problems:
        print("MISMATCH", k, "|", w, "|", detail)
    sys.exit(1)
print("every check passed")
