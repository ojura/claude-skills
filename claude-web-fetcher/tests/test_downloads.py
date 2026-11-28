"""Tests of the file downloads (claude_web.fetch_file, dump/files.py) and of the export download
(claude_web.download_export), against stubs. Nothing here reaches claude.ai.

usage: python3 -I -B tests/test_downloads.py [scratch_dir]

The file tests replace ClaudeWeb._request, so the endpoint fallbacks of fetch_file run as
they do against claude.ai, and run dump/files.py in a child process. The export tests serve
the part list and the parts from a local HTTP server that can cut a response short or
refuse it. Exits with status 1 when a test fails.
"""
import sys, os, json, io, shutil, subprocess, tempfile, threading, traceback, zipfile, hashlib
import http.server

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, SKILL)
import claude_web
from claude_web import ClaudeWeb, FileRef, HTTPError, ExportIncomplete

SCRATCH = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="cwf-downloads-")
os.makedirs(SCRATCH, exist_ok=True)
PNG = b"\x89PNG\r\n\x1a\n"
failures = []


def check(cond, what):
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        failures.append(what)


# ---- stub client: the files' bytes keyed by URL --------------------------------------------

STUB = r'''
import sys, os, json, base64
sys.path.insert(0, {skill!r})
import claude_web
SERVED = json.load(open({served!r}))       # url -> {{"status", "b64", "ct"}}
LOG = {log!r}
INTERRUPT_AT = {interrupt_at!r}
calls = [0]
class Stub(claude_web.ClaudeWeb):
    def __init__(self, *a, **k):
        self.org_id = "org"
    def close(self):
        pass
    def _request(self, path, headers=None):
        calls[0] += 1
        if INTERRUPT_AT and calls[0] == INTERRUPT_AT:
            raise KeyboardInterrupt
        open(LOG, "a").write(path + "\n")
        r = SERVED.get(path)
        if r is None:
            raise claude_web.HTTPError(404, path, '{{"error": "not found"}}')
        if r["status"] != 200:
            raise claude_web.HTTPError(r["status"], path, r.get("text", ""))
        return base64.b64decode(r["b64"]), r.get("ct", "")
claude_web.ClaudeWeb = Stub
sys.modules["claude_web"] = claude_web
sys.argv = ["files.py"] + sys.argv[1:]
import runpy
runpy.run_path({files_py!r}, run_name="__main__")
'''


def served_entry(data, status=200, ct=""):
    import base64
    return {"status": status, "b64": base64.b64encode(data).decode(), "ct": ct}


def contents_url(fid):
    return f"/api/organizations/org/files/{fid}/contents"


def preview_url(fid):
    return f"/api/org/files/{fid}/preview"


def zip_of(name, data):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, data)
    return b.getvalue()


def run_files(case_dir, convo, served, interrupt_at=0):
    """Run dump/files.py on `convo` with the stub; return (exit status, stdout, manifest)."""
    os.makedirs(case_dir, exist_ok=True)
    conv_path = os.path.join(case_dir, "conversation.json")
    json.dump(convo, open(conv_path, "w"))
    served_path = os.path.join(case_dir, "served.json")
    json.dump(served, open(served_path, "w"))
    stub_path = os.path.join(case_dir, "stub_run.py")
    open(stub_path, "w").write(STUB.format(skill=SKILL, served=served_path, log=os.path.join(case_dir, "requests.log"),
                                           interrupt_at=interrupt_at, files_py=os.path.join(SKILL, "dump", "files.py")))
    p = subprocess.run([sys.executable, "-I", "-B", stub_path, conv_path, case_dir], capture_output=True, text=True, timeout=120)
    man_path = os.path.join(case_dir, "files", "manifest.json")
    man = json.load(open(man_path)) if os.path.exists(man_path) else None
    return p.returncode, p.stdout + p.stderr, man


def msg(i, sender, content, files=None):
    return {"uuid": f"00000000-0000-4000-8000-{i:012d}", "index": i, "sender": sender,
            "created_at": f"2026-01-01T10:00:{i:02d}.000000Z", "content": content, "files": files or []}


def convo_of(msgs):
    return {"uuid": "11111111-1111-4111-8111-111111111111", "chat_messages": msgs}


def local_bytes(case_dir, man, key):
    return open(os.path.join(case_dir, man[key]["local"]), "rb").read()


def test_same_named_outputs():
    """Three present_files outputs named report.txt in different directories, then a second run."""
    case = os.path.join(SCRATCH, "same-named")
    shutil.rmtree(case, ignore_errors=True)
    paths = [f"/mnt/user-data/outputs/{d}/report.txt" for d in "abc"]
    convo = convo_of([msg(1, "assistant", [{"type": "tool_result", "name": "present_files", "tool_use_id": "t1",
                                             "content": [{"type": "local_resource", "file_path": p, "name": "report.txt"} for p in paths]}])])
    served = {f"/api/organizations/org/conversations/{convo['uuid']}/wiggle/download-files?paths="
              + claude_web.urllib.parse.quote(p): served_entry(zip_of("report.txt", f"bytes of {p}".encode())) for p in paths}
    code, out, man = run_files(case, convo, served)
    check(code == 0 and man is not None and len(man) == 3, "same-named outputs: three manifest entries " + out.strip()[-120:])
    check(len({v["local"] for v in man.values()}) == 3, "same-named outputs: three different local paths")
    check(all(local_bytes(case, man, p) == f"bytes of {p}".encode() for p in paths), "same-named outputs: each file holds its own bytes")
    check(all(v["endpoint"] == "wiggle/download-files" for v in man.values()), "same-named outputs: endpoint recorded")
    before = {k: v["local"] for k, v in man.items()}
    code, out, man = run_files(case, convo, served)
    check("downloaded 0, already present 3" in out, "second run: nothing downloaded again: " + out.strip()[-80:])
    check({k: v["local"] for k, v in man.items()} == before, "second run: the paths stay the same")
    reqs = open(os.path.join(case, "requests.log")).read().splitlines()
    check(len(reqs) == 3, f"second run: no requests made ({len(reqs)} in both runs)")


def test_names_and_versions():
    """Delivered files whose names leave the directory, are empty, are too long, and repeat
    within one minute."""
    case = os.path.join(SCRATCH, "names")
    shutil.rmtree(case, ignore_errors=True)
    long = "x" * 300 + ".txt"
    deliveries = [("cccccccc-0000-4000-8000-000000000001", "/home/claude/../../etc/passwd"),
                  ("cccccccc-0000-4000-8000-000000000002", "/home/claude/.."),
                  ("cccccccc-0000-4000-8000-000000000003", "/home/claude/" + long),
                  ("cccccccc-0000-4000-8000-000000000004", "/home/claude/" + "y" * 300 + ".txt"),
                  ("cccccccc-0000-4000-8000-000000000005", "/home/claude/notes.md"),
                  ("dddddddd-0000-4000-8000-000000000006", "/home/claude/notes.md")]
    convo = convo_of([msg(1, "assistant", [{"type": "tool_result", "name": "SendUserFile", "tool_use_id": "t1", "content": [],
                                             "file_deliveries": [{"file_uuid": f, "path": p} for f, p in deliveries]}])])
    served = {contents_url(f): served_entry(f.encode()) for f, _ in deliveries}
    code, out, man = run_files(case, convo, served)
    check(code == 0 and man is not None and len(man) == 6, "names: six entries " + out.strip()[-120:])
    root = os.path.realpath(os.path.join(case, "files"))
    inside = all(os.path.realpath(os.path.join(case, v["local"])).startswith(root + os.sep) for v in man.values())
    check(inside, "names: every file is inside files/")
    check(all(len(os.path.basename(v["local"]).encode()) <= 250 for v in man.values()), "names: every name fits in 250 bytes")
    check(len({v["local"] for v in man.values()}) == 6, "names: six different paths")
    check(all(local_bytes(case, man, f) == f.encode() for f, _ in deliveries), "names: each file holds its own bytes")


def test_interrupted_run():
    """An interruption during the third request leaves the first two in the manifest."""
    case = os.path.join(SCRATCH, "interrupted")
    shutil.rmtree(case, ignore_errors=True)
    files = [{"file_uuid": f"aaaaaaaa-0000-4000-8000-00000000000{i}", "file_name": n, "file_kind": "document", "size_bytes": 3}
             for i, n in enumerate(["a.txt", "b.txt", "c.txt", "d.txt"])]
    convo = convo_of([msg(1, "human", [{"type": "text", "text": "hi"}], files=files)])
    served = {contents_url(f["file_uuid"]): served_entry(f["file_name"].encode()) for f in files}
    code, out, man = run_files(case, convo, served, interrupt_at=3)
    check(code != 0 and man is not None and len(man) == 2, f"interrupted: manifest written for the files that arrived ({len(man or {})})")
    code, out, man = run_files(case, convo, served)
    check(code == 0 and "downloaded 2, already present 2" in out, "interrupted: the next run fetches only the rest: " + out.strip()[-80:])
    on_disk = sorted(os.listdir(os.path.join(case, "files", "uploads")))
    check(on_disk == ["a.txt", "b.txt", "c.txt", "d.txt"], f"interrupted: no extra files on disk {on_disk}")


def test_failures_and_fallbacks():
    """A failed download, an image that only the preview has, an upload that only the sandbox
    VM has, and a 500 whose body contains "404"."""
    case = os.path.join(SCRATCH, "fallbacks")
    shutil.rmtree(case, ignore_errors=True)
    up_gone, up_ok, up_500 = "eeeeeeee-0000-4000-8000-000000000001", "eeeeeeee-0000-4000-8000-000000000002", "eeeeeeee-0000-4000-8000-000000000003"
    img = "ffffffff-0000-4000-8000-000000000001"
    files = [{"file_uuid": up_gone, "file_name": "my scan.pdf", "file_kind": "document"},
             {"file_uuid": up_ok, "file_name": "ok.txt", "file_kind": "document"},
             {"file_uuid": up_500, "file_name": "broken.txt", "file_kind": "document"}]
    convo = convo_of([msg(1, "human", [{"type": "text", "text": "hi"}], files=files),
                      msg(2, "assistant", [{"type": "tool_result", "name": "Read", "tool_use_id": "t1",
                                            "content": [{"type": "image", "file_uuid": img}]}])])
    served = {contents_url(up_ok): served_entry(b"ok"),
              contents_url(up_500): {"status": 500, "text": "request req_0404abc failed"},
              preview_url(img): served_entry(b"RIFF\x00\x00\x00\x00WEBPVP8 ", ct="image/webp"),
              f"/api/organizations/org/conversations/{convo['uuid']}/wiggle/download-file?path="
              + claude_web.urllib.parse.quote("/mnt/user-data/uploads/my_scan.pdf", safe=""): served_entry(b"%PDF-1.4")}
    code, out, man = run_files(case, convo, served)
    check(code == 1, "fallbacks: exit status 1 when a file failed")
    check(up_500 not in man and "broken.txt" in out and "HTTP 500" in out, "fallbacks: a 500 mentioning 404 is a failure, not a fallback")
    check(man.get(up_gone, {}).get("endpoint") == "wiggle/download-file", "fallbacks: upload read from the sandbox VM under its underscore name")
    check(man.get(img, {}).get("endpoint") == "files/preview" and man[img]["local"].endswith(".webp")
          and man[img]["media_type"] == "image/webp", "fallbacks: tool-result image from the preview, recorded as such")
    check(man.get(up_ok, {}).get("endpoint") == "files/contents", "fallbacks: original bytes from files/contents")
    served[contents_url(up_500)] = served_entry(b"fixed")
    code, out, man = run_files(case, convo, served)
    check(code == 0 and "downloaded 1, already present 3" in out, "fallbacks: the next run fetches only the failed file: " + out.strip()[-80:])


def test_older_manifest():
    """A manifest from the older files.py, in which three entries record one path."""
    case = os.path.join(SCRATCH, "older-manifest")
    shutil.rmtree(case, ignore_errors=True)
    paths = [f"/mnt/user-data/outputs/{d}/report.txt" for d in "abc"]
    convo = convo_of([msg(1, "assistant", [{"type": "tool_result", "name": "present_files", "tool_use_id": "t1",
                                             "content": [{"type": "local_resource", "file_path": p, "name": "report.txt"} for p in paths]}])])
    os.makedirs(os.path.join(case, "files", "wiggle"))
    open(os.path.join(case, "files", "wiggle", "wiggle_report.txt"), "w").write("bytes of " + paths[2])
    json.dump({p: {"local": "files/wiggle/wiggle_report.txt", "bytes": len("bytes of " + paths[2]), "kind": "wiggle"} for p in paths},
              open(os.path.join(case, "files", "manifest.json"), "w"))
    served = {f"/api/organizations/org/conversations/{convo['uuid']}/wiggle/download-files?paths="
              + claude_web.urllib.parse.quote(p): served_entry(zip_of("report.txt", f"bytes of {p}".encode())) for p in paths}
    code, out, man = run_files(case, convo, served)
    check(code == 0 and len({v["local"] for v in man.values()}) == 3, "older manifest: the three entries get three paths")
    check(all(local_bytes(case, man, p) == f"bytes of {p}".encode() for p in paths), "older manifest: each holds its own bytes")
    on_disk = [os.path.join(r, f) for r, _, fs in os.walk(os.path.join(case, "files", "wiggle")) for f in fs]
    check(len(on_disk) == 3, f"older manifest: no file left that the manifest does not list ({len(on_disk)})")


# ---- export: a local HTTP server in place of the signed GCS urls ---------------------------

class Server(http.server.BaseHTTPRequestHandler):
    routes = {}        # path -> bytes
    cut = {}           # path -> number of responses still to cut short
    refuse = set()     # paths answered 403
    hits = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Server.hits.append((self.path, self.headers.get("Range")))
        if self.path in Server.refuse:
            self.send_response(403); self.end_headers(); return
        body = Server.routes.get(self.path)
        if body is None:
            self.send_response(404); self.end_headers(); return
        start = 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
        else:
            self.send_response(200)
        part = body[start:]
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        if Server.cut.get(self.path, 0) > 0:
            Server.cut[self.path] -= 1
            self.wfile.write(part[:len(part) // 2])
            self.wfile.flush()
            self.connection.shutdown(2)
            return
        self.wfile.write(part)


def export_client(base, nonce_urls):
    class ExportStub(ClaudeWeb):
        def __init__(self):
            self.org_id = "org"
            self.posted = []

        def export_signed_url(self, nonce):
            self.posted.append(nonce)
            if nonce not in nonce_urls:
                raise RuntimeError("export link already spent (nonce used)")
            return base + nonce_urls[nonce]
    return ExportStub()


def test_export():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    claude_web._DOWNLOAD_URL_PREFIXES = ("https://", base)
    big = zip_of("conversations.json", os.urandom(300_000))
    parts = [{"category": c, "filename": f"{c}-000.zip", "export_url": f"https://claude.ai/export/org/download/n{c}"}
             for c in ("projects", "frames", "conversations")]
    Server.routes = {"/list": json.dumps({"instructions": "…", "data_files": parts}).encode(),
                     "/projects": zip_of("projects.json", b"[]"), "/conversations": big, "/frames": b"not a zip",
                     "/junk": b"<html>sign in</html>", "/zip": zip_of("x", b"y")}
    Server.cut = {"/conversations": 1}
    d = os.path.join(SCRATCH, "export")
    shutil.rmtree(d, ignore_errors=True)
    c = export_client(base, {"nprojects": "/projects", "nframes": "/frames", "nconversations": "/conversations"})
    try:
        c.download_export(base + "/list", d)
        check(False, "export: a part that is not a zip must fail")
    except ExportIncomplete as e:
        check(list(e.failed) == ["frames-000.zip"], f"export: only the bad part failed {list(e.failed)}")
        check(e.failed["frames-000.zip"]["signed_url"] == base + "/frames" and e.failed["frames-000.zip"]["export_url"].endswith("nframes"),
              "export: the failure lists the export_url and the signed url")
        names = sorted(p.name for p in e.paths)
        check(names == ["conversations-000.zip", "export-manifest.json", "projects-000.zip"], f"export: the other parts were written {names}")
    got = open(os.path.join(d, "conversations-000.zip"), "rb").read()
    check(got == big, "export: a part cut short is resumed and complete")
    ranges = [r for p, r in Server.hits if p == "/conversations"]
    check(len(ranges) == 2 and ranges[0] is None and ranges[1] and ranges[1].startswith("bytes="), f"export: the retry asks for the rest {ranges}")
    check(not os.path.exists(os.path.join(d, "frames-000.zip")) and os.path.exists(os.path.join(d, "frames-000.zip.part")),
          "export: nothing under the final name for the failed part; the bytes stay as .part")
    # a second run posts only the nonce of the part that is missing
    c2 = export_client(base, {"nframes": "/frames"})
    Server.routes["/frames"] = zip_of("frames.json", b"[]")
    paths = c2.download_export(base + "/list", d)
    check(c2.posted == ["nframes"] and len(paths) == 4, f"export: a second run posts only the missing part's nonce {c2.posted}")
    # a refused signed url is not retried
    Server.refuse = {"/projects"}
    Server.hits = []
    d3 = os.path.join(SCRATCH, "export-refused")
    shutil.rmtree(d3, ignore_errors=True)
    c3 = export_client(base, {"nprojects": "/projects", "nframes": "/frames", "nconversations": "/conversations"})
    try:
        c3.download_export(base + "/list", d3)
        check(False, "export: a refused part must fail")
    except ExportIncomplete as e:
        check(list(e.failed) == ["projects-000.zip"] and "403" in e.failed["projects-000.zip"]["error"], "export: a 403 is reported")
        check(sum(1 for p, _ in Server.hits if p == "/projects") == 1, "export: a 403 is not retried")
    Server.refuse = set()
    # neither a zip nor a part list
    d4 = os.path.join(SCRATCH, "export-junk")
    shutil.rmtree(d4, ignore_errors=True)
    try:
        export_client(base, {}).download_export(base + "/junk", d4)
        check(False, "export: an HTML answer must be refused")
    except ValueError as e:
        check(os.listdir(d4) == ["export-response.bin"], f"export: an HTML answer is refused and kept as export-response.bin {os.listdir(d4)}")
    d5 = os.path.join(SCRATCH, "export-zip")
    shutil.rmtree(d5, ignore_errors=True)
    p = export_client(base, {}).download_export(base + "/zip", d5)
    check([x.name for x in p] == ["export.zip"], "export: a url that leads to a zip is saved as export.zip")
    httpd.shutdown()


def test_find_files_and_404():
    """list_files lists tool-result images once, and fetch_file reads a 404 from the status."""
    convo = convo_of([msg(1, "assistant", [{"type": "tool_result", "name": "Read", "tool_use_id": "t1",
                                            "content": [{"type": "image", "file_uuid": "img1"}, {"type": "image", "file_uuid": "img1"}]},
                                           {"type": "tool_result", "name": "Read", "tool_use_id": "t2",
                                            "content": [{"type": "image", "file_uuid": "img2", "preview_url": "x"}]}])])
    refs = claude_web.list_files(convo)
    check([(r.kind, r.key) for r in refs] == [("tool_image", "img1"), ("tool_image", "img2")], "list_files: tool-result images, each once")

    class C(ClaudeWeb):
        def __init__(self, status, body):
            self.org_id, self.status, self.body, self.asked = "org", status, body, []

        def _request(self, path, headers=None):
            self.asked.append(path)
            if "contents" in path:
                raise HTTPError(self.status, path, self.body)
            return PNG, ""
    c = C(500, "error id 404404")
    try:
        c.fetch_file(refs[0])
        check(False, "fetch_file: a 500 must raise")
    except HTTPError as e:
        check(e.status == 500 and len(c.asked) == 1, "fetch_file: a 500 whose text contains 404 does not fall back")
    c = C(404, "")
    d = c.fetch_file(refs[0])
    check(d.endpoint == "files/preview" and d.media_type == "image/png", "fetch_file: a 404 falls back to the preview, type from the bytes")


for t in (test_find_files_and_404, test_same_named_outputs, test_names_and_versions, test_interrupted_run,
          test_failures_and_fallbacks, test_older_manifest, test_export):
    print("==", t.__name__)
    try:
        t()
    except Exception:
        traceback.print_exc()
        failures.append(t.__name__ + " raised")
print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
