"""Mutation test for verify.py: every edit of the rendered Markdown below must make it fail.

usage: python3 -I -B verify_md_mutations.py [<conv_dir>]

Without an argument the test builds a small conversation in a temporary directory: two
branches, a pasted text, a file listed in files/manifest.json and an image that is not, an
export copy with an injected prompt, a SendUserMessage call and a tool result stored as a
message of its own, and a Code session's events with a recalled message and the same text
answered in two turns. It runs session_thinking.py
on it and checks that each thinking block got the event of its own turn, then runs render.py
and verify.py; verify.py must pass and list the missing image as not downloaded. At the end it
renders again without the export, thinking.json and the events: verify.py must pass, and fail
once the export is back, since the output was rendered without it.

With <conv_dir>, a dump directory (conversation.json and files/manifest.json, and optionally
conversation.export.json, thinking.json and session-events.jsonl), the test reads those files
through symlinks from a temporary directory and renders there instead; <conv_dir> itself is
not written.

Then each mutation edits transcript.md or branches.md, and verify.py must exit with status 1.
On the built-in conversation, a mutation that leaves the files unchanged counts as a failure
of the test; on a given dump it is reported as skipped, since the dump may lack what it edits
(an older files/manifest.json has no endpoint field, for example). The scripts under test
are the ones in the dump/ directory above this file. Exits with status 1 if any check fails.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

DUMP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, DUMP)
import thinking_key  # noqa: E402
import markdown_format as F  # noqa: E402

failures = []


def run(script, d):
    r = subprocess.run([sys.executable, "-I", "-B", os.path.join(DUMP, script), d],
                       capture_output=True, text=True, timeout=600)
    return r.returncode, r.stdout + r.stderr


def check(ok, what):
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        failures.append(what)


# --- the built-in conversation ---
ROOT = "00000000-0000-4000-8000-000000000000"
U = {k: f"{n:08x}-0000-4000-8000-{n:012x}" for n, k in enumerate(
    ["conv", "m0", "m1", "m2", "m3", "m4", "f1", "f2", "p1", "exonly", "recalled", "ev_recalled",
     "ev_m0", "ev_m3", "account"], start=1)}


def ts(sec):
    return f"2026-01-01T10:{sec // 60:02d}:{sec % 60:02d}.{(sec * 7919) % 1000000:06d}Z"


def build_fixture(d):
    os.makedirs(os.path.join(d, "files", "uploads"))
    open(os.path.join(d, "files", "uploads", "notes.txt"), "w").write("twelve bytes")
    th = lambda a, b, s: {"type": "thinking", "start_timestamp": ts(a), "stop_timestamp": ts(b), "cut_off": False,
                          "hidden": False, "thinking_hidden": True, "truncated": False, "summaries": [{"summary": s}]}
    tx = lambda a, text: {"type": "text", "start_timestamp": ts(a), "stop_timestamp": ts(a), "text": text}
    m0 = {"uuid": U["m0"], "index": 0, "sender": "human", "parent_message_uuid": ROOT, "created_at": ts(0),
          "updated_at": ts(1), "truncated": False, "content": [tx(0, "Please look at the file.")],
          "files": [{"file_kind": "document", "file_uuid": U["f1"], "file_name": "notes.txt", "size_bytes": 12,
                     "created_at": ts(0), "success": True}],
          "attachments": [{"id": U["p1"], "file_name": "paste.txt", "file_type": "text/plain", "file_size": 5,
                           "extracted_content": "hello", "created_at": ts(0)}]}
    m1 = {"uuid": U["m1"], "index": 1, "sender": "assistant", "parent_message_uuid": U["m0"], "created_at": ts(20),
          "updated_at": ts(20), "truncated": False, "stop_reason": "end_turn", "content": [
              th(2, 4, "Reading the file."), tx(5, "I read it."),
              {"type": "tool_use", "id": "toolu_T1", "name": "Bash", "start_timestamp": ts(6), "stop_timestamp": ts(7),
               "message": "Ran a command", "integration_name": "Claude Code",
               "input": {"command": "echo hi\nls", "description": "List", "timeout": 5}},
              {"type": "tool_result", "tool_use_id": "toolu_T1", "name": "Bash", "is_error": True,
               "start_timestamp": ts(8), "stop_timestamp": ts(8), "integration_name": "Claude Code",
               "content": [{"type": "text", "text": "error!"},
                           {"type": "image", "file_uuid": U["f2"], "preview_url": f"/api/x/files/{U['f2']}/preview"}]},
              th(10, 12, "Checking the result."), tx(13, "Done.")]}
    m2 = {"uuid": U["m2"], "index": 2, "sender": "human", "parent_message_uuid": U["m1"], "created_at": ts(60),
          "updated_at": ts(60), "truncated": False, "content": [tx(60, "Thanks")]}
    m3 = {"uuid": U["m3"], "index": 3, "sender": "human", "parent_message_uuid": U["m1"], "created_at": ts(120),
          "updated_at": ts(120), "truncated": False, "content": [tx(120, "Thanks, once more please")]}
    m4 = {"uuid": U["m4"], "index": 4, "sender": "assistant", "parent_message_uuid": U["m3"], "created_at": ts(130),
          "updated_at": ts(130), "truncated": False, "stop_reason": "end_turn",
          "content": [th(122, 124, "Answering again."), tx(125, "Done.")]}
    conv = {"uuid": U["conv"], "name": "Fixture", "model": "claude-test", "created_at": ts(0), "updated_at": ts(130),
            "settings": {"thinking_mode": "auto"}, "current_leaf_message_uuid": U["m4"],
            "chat_messages": [m0, m1, m2, m3, m4]}
    json.dump(conv, open(os.path.join(d, "conversation.json"), "w"))
    exm = lambda m, content: {"uuid": m["uuid"], "sender": m["sender"], "created_at": m["created_at"],
                              "updated_at": m["updated_at"], "parent_message_uuid": m["parent_message_uuid"],
                              "text": "\n\n".join(b["text"] for b in content if b["type"] == "text"), "content": content}
    strip = lambda b: {k: v for k, v in b.items() if k not in ("start_timestamp", "stop_timestamp")}
    export = {"uuid": U["conv"], "name": "Fixture", "created_at": ts(0), "updated_at": ts(130),
              "account": {"uuid": U["account"]}, "chat_messages": [
                  exm(m0, [{"type": "injected_prompt_block", "prompt": "The date is 2026-01-01.",
                            "injection_source": "date_note", "start_timestamp": ts(0), "stop_timestamp": ts(0)},
                           {"type": "document", "file_uuid": U["p1"], "title": "paste.txt"},
                           strip(m0["content"][0])]),
                  exm(m1, [strip(b) for b in m1["content"] if b["type"] != "text" or b["text"] == "Done."]
                      + [{"type": "tool_use", "id": "toolu_S1", "name": "SendUserMessage",
                          "input": {"message": "I read it.", "attachments": []}},
                         {"type": "tool_result", "tool_use_id": "toolu_S1", "is_error": False,
                          "content": [{"type": "text", "text": "Message delivered to user."}]}]),
                  dict(exm(m2, [strip(m2["content"][0])]), parent_message_uuid=U["exonly"]),
                  exm(m3, [strip(m3["content"][0])]),
                  exm(m4, [strip(b) for b in m4["content"]]),
                  {"uuid": U["exonly"], "sender": "human", "created_at": ts(8), "updated_at": ts(8),
                   "parent_message_uuid": U["m1"], "text": "",
                   "content": [{"type": "tool_result", "tool_use_id": "toolu_T1", "is_error": True,
                                "content": [{"type": "text", "text": "error!"}]}]}]}
    json.dump(export, open(os.path.join(d, "conversation.export.json"), "w"))
    json.dump({U["f1"]: {"local": "files/uploads/notes.txt", "bytes": 12, "kind": "upload", "name": "notes.txt",
                         "created_at": ts(0), "message_uuid": U["m0"], "endpoint": "files/preview",
                         "media_type": "image/webp"}},
              open(os.path.join(d, "files", "manifest.json"), "w"))
    ev, seq = [], [0]

    def add(t, created, payload, source="worker", **extra):
        seq[0] += 1
        ev.append({"event_id": f"e{seq[0]}", "event_type": t, "sequence_num": str(seq[0]), "created_at": created,
                   "source": source, "payload": payload, **extra})

    asst = lambda sec, block, uuid: {"type": "assistant", "uuid": uuid, "session_id": "s", "timestamp": ts(sec),
                                     "message": {"role": "assistant", "content": [block], "stop_reason": None}}
    sig = lambda s, text: {"type": "thinking", "thinking": text + "\n…", "signature": s}
    add("user", ts(0), {"type": "user", "uuid": U["ev_m0"], "bard_message_id": U["m0"],
                        "message": {"role": "user", "content": [{"type": "text", "text": "Please look at the file."}]}},
        source="client", received_at=ts(1))
    add("assistant", ts(4), asst(4, sig("sig-m1-0", "Reading the file."), "a1"))
    add("assistant", ts(5), asst(5, {"type": "tool_use", "id": "toolu_S1", "name": "SendUserMessage",
                                     "input": {"message": "I read it."}}, "a2"))
    add("user", ts(5), {"type": "user", "uuid": "u1", "timestamp": ts(5), "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_S1", "content": "ok"}]}})
    add("assistant", ts(6), asst(6, {"type": "tool_use", "id": "toolu_T1", "name": "Bash", "input": {}}, "a3"))
    add("user", ts(8), {"type": "user", "uuid": "u2", "timestamp": ts(8), "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_T1", "content": "error!"}]}})
    add("assistant", ts(12), asst(12, sig("sig-m1-1", "Checking the result."), "a4"))
    add("assistant", ts(13), asst(13, {"type": "text", "text": "Done."}, "a5"))
    add("result", ts(14), {"type": "result", "subtype": "success"})
    add("user", ts(30), {"type": "user", "uuid": U["ev_recalled"], "bard_message_id": U["recalled"],
                         "priority": "next", "message": {"role": "user", "content": [
                             {"type": "text", "text": "Never mind this one."}]}}, source="client", received_at=ts(31))
    add("control_request", ts(32), {"type": "control_request", "request_id": "r1",
                                    "request": {"subtype": "cancel_async_message", "message_uuid": U["ev_recalled"]}},
        source="client", received_at=ts(32))
    add("control_response", ts(33), {"type": "control_response", "response": {
        "request_id": "r1", "subtype": "success", "response": {"cancelled": True}}})
    add("user", ts(120), {"type": "user", "uuid": U["ev_m3"], "bard_message_id": U["m3"], "message": {
        "role": "user", "content": [{"type": "text", "text": "Thanks, once more please"}]}},
        source="client", received_at=ts(121))
    add("assistant", ts(124), asst(124, sig("sig-m4-0", "Answering again."), "a6"))
    add("assistant", ts(125), asst(125, {"type": "text", "text": "Done."}, "a7"))
    with open(os.path.join(d, "session-events.jsonl"), "w") as f:
        for e in ev:
            f.write(json.dumps(e) + "\n")


def link_dump(src, d):
    """Make d read the dump in src through symlinks; render.py writes its own files in d."""
    os.makedirs(os.path.join(d, "files"))
    for name in ("conversation.json", "conversation.export.json", "thinking.json", "session-events.jsonl"):
        if os.path.exists(os.path.join(src, name)):
            os.symlink(os.path.abspath(os.path.join(src, name)), os.path.join(d, name))
    os.symlink(os.path.abspath(os.path.join(src, "files", "manifest.json")), os.path.join(d, "files", "manifest.json"))


# --- mutations: (name, function of (transcript, branches) returning (transcript, branches, edits)) ---
def sub(pattern, repl, text, flags=re.M):
    return re.subn(pattern, repl, text, flags=flags)


def m_result_headings(t, b):
    t, n = sub(r"^\*\*Result\*\* .*\n\n", "", t)
    return t, b, n


def m_relabel_errors(t, b):
    t, n = sub(r"^(\*\*Result\*\* .*?) · error", r"\1 · ok", t)
    return t, b, n


def m_tool_names_times(t, b):
    t, n = sub(r"^\*\*Tool call\*\* `[^`]*` (`[^`]*`)(.*?)start_timestamp \S+", r"**Tool call** `WrongToolName` \1\2start_timestamp 1999-01-01T00:00:00Z", t)
    return t, b, n


def m_timestamps(t, b):
    t, n1 = sub(r"^(## #\d+ (?:User|Claude) · )\S+$", r"\g<1>1999-01-01T00:00:00Z", t)
    t, n2 = sub(r"^(\*\*Thinking\*\*.*?start_timestamp )\S+", r"\g<1>1999-01-01T00:00:00Z", t)
    return t, b, n1 + n2


def m_json_lines(t, b):
    t, n = sub(r'^  "[A-Za-z_]+": (?:-?\d+(?:\.\d+)?|true|false|null),?\n', "", t)
    return t, b, n


def m_reverse_sections(t, b):
    parts = t.split('<a id="m-')
    return parts[0] + "".join('<a id="m-' + s for s in parts[1:][::-1]), b, len(parts) - 1


def m_meta_lines(t, b):
    t, n = sub(r"^uuid `[0-9a-f-]{36}` · parent `[0-9a-f-]{36}`.*$", "uuid `x` · parent `y`", t)
    return t, b, n


def m_swap_blocks(t, b):
    """Swap the first two blocks of every message whose first two blocks are thinking and text."""
    pat = re.compile(r"^(\*\*Thinking\*\*.*?)(?=^\*\*Text\*\*)(^\*\*Text\*\*.*?)(?=^\*\*|^<a id=|\Z)", re.M | re.S)
    t, n = pat.subn(lambda m: m.group(2) + m.group(1), t)
    return t, b, n


def m_signatures(t, b):
    t, n = sub(r"^<details><summary>signature.*?</details>\n\n", "", t, re.M | re.S)
    return t, b, n


def m_file_links(t, b):
    t, n = sub(r"\]\((files/[^)]*)\)", r"](files/elsewhere/\1)", t)
    return t, b, n


def m_text_words(t, b):
    t, n = sub(r"^(\*\*Text\*\*.*\n\n)(\S+)", r"\1CHANGED", t)
    return t, b, n


def m_inputs_line(t, b):
    t, n = sub(r"^Rendered from .*$", "Rendered from `conversation.json`.", t)
    return t, b, n


def m_drop_events(t, b):
    i = b.find(F.EVENTS_HEADING)
    return t, (b[:i] if i >= 0 else b), int(i >= 0)


def m_event_pointers(t, b):
    t, n = sub(r"^> The message sent at .*\n\n", "", t)
    return t, b, n


def m_pasted_text(t, b):
    t, n = sub(r"^(\*\*Pasted text\*\*[^\n]*\n\n`{3,}\n)[^\n]+", r"\1", t)
    return t, b, n


def m_export_parents(t, b):
    t, n1 = sub(r" · parent in the export `[0-9a-f-]+`", "", t)
    b, n2 = sub(r" · parent in the export `[0-9a-f-]+`", "", b)
    return t, b, n1 + n2


def m_export_only(t, b):
    t, n = sub(r"^_The export stores the content of .*\n\n", "", t)
    return t, b, n


def m_manifest_fields(t, b):
    t, n = sub(r" · endpoint files/preview", " · endpoint files/contents", t)
    return t, b, n


def m_branch_order(t, b):
    """Move the first message section of branches.md to the end of the file."""
    m = re.search(r'^<a id="m-.*?(?=^<a id=|^# |\Z)', b, re.M | re.S)
    if not m:
        return t, b, 0
    return t, b[:m.start()] + b[m.end():] + m.group(0), 1


MUTATIONS = [("result headings deleted", m_result_headings), ("failed results relabelled ok", m_relabel_errors),
             ("tool call names and times changed", m_tool_names_times),
             ("message and thinking timestamps replaced", m_timestamps),
             ("numeric and boolean JSON input lines deleted", m_json_lines),
             ("message sections in reverse order", m_reverse_sections),
             ("uuid and parent lines replaced", m_meta_lines), ("thinking and text blocks swapped", m_swap_blocks),
             ("signatures deleted", m_signatures), ("file links pointed elsewhere", m_file_links),
             ("first word of text blocks changed", m_text_words), ("inputs line changed", m_inputs_line),
             ("message events dropped from branches.md", m_drop_events),
             ("pointers to message events deleted", m_event_pointers), ("pasted text emptied", m_pasted_text),
             ("first message of branches.md moved to the end", m_branch_order),
             ("parents in the export deleted", m_export_parents),
             ("lines for messages only the export has deleted", m_export_only),
             ("download endpoint changed", m_manifest_fields)]


def main():
    work = tempfile.mkdtemp(prefix="verify-md-")
    try:
        d = os.path.join(work, "dump")
        if len(sys.argv) > 1:
            os.makedirs(d)
            link_dump(sys.argv[1], d)
        else:
            os.makedirs(d)
            build_fixture(d)
            code, out = run("session_thinking.py", d)
            check(code == 0, "session_thinking.py runs on the built-in conversation")
            th = json.load(open(os.path.join(d, "thinking.json")))
            sig = lambda m, k: th.get(thinking_key.make(U[m], k), {}).get("signature")
            check((sig("m1", 0), sig("m1", 1), sig("m4", 0)) == ("sig-m1-0", "sig-m1-1", "sig-m4-0"),
                  "each thinking block got the event of its own turn, where the text after it occurs twice")
        code, out = run("render.py", d)
        check(code == 0, "render.py runs" + ("" if code == 0 else ": " + out[-800:]))
        code, out = run("verify.py", d)
        check(code == 0, "verify.py passes on the unchanged output" + ("" if code == 0 else ": " + out[-1500:]))
        if len(sys.argv) == 1:
            check(f"NOT DOWNLOADED {U['f2']}" in out, "verify.py lists the image missing from the manifest")
        t0 = open(os.path.join(d, "transcript.md"), newline="").read()
        b0 = open(os.path.join(d, "branches.md"), newline="").read()
        for name, fn in MUTATIONS:
            t, b, n = fn(t0, b0)
            if not n or (t, b) == (t0, b0):
                if len(sys.argv) > 1:
                    print(f"skip  {name}: the given dump has nothing it changes", flush=True)
                else:
                    check(False, f"mutation '{name}' found something to change")
                continue
            open(os.path.join(d, "transcript.md"), "w", newline="").write(t)
            open(os.path.join(d, "branches.md"), "w", newline="").write(b)
            code, out = run("verify.py", d)
            first = next((ln for ln in out.splitlines() if ln.startswith("MISMATCH ")), "")
            check(code == 1, f"verify.py fails after: {name} ({n} edits){' -> ' + first[:150] if first else ''}")
        open(os.path.join(d, "transcript.md"), "w", newline="").write(t0)
        open(os.path.join(d, "branches.md"), "w", newline="").write(b0)
        if len(sys.argv) == 1:
            optional = ("conversation.export.json", "thinking.json", "session-events.jsonl")
            for name in optional:
                os.rename(os.path.join(d, name), os.path.join(work, name))
            code, out = run("render.py", d)
            head = open(os.path.join(d, "transcript.md")).read(2000)
            check(code == 0 and all(f"without `{n}`" in head for n in optional),
                  "render.py without the optional inputs runs and says which inputs it left out")
            code, out = run("verify.py", d)
            check(code == 0, "verify.py passes on output rendered without the optional inputs"
                  + ("" if code == 0 else ": " + out[-800:]))
            os.rename(os.path.join(work, optional[0]), os.path.join(d, optional[0]))
            code, out = run("verify.py", d)
            check(code == 1 and "inputs line differs" in out,
                  "verify.py fails when an input is present that render.py did not use")
    finally:
        shutil.rmtree(work)
    print(f"{len(failures)} failures")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
