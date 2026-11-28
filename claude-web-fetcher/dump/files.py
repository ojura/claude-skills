"""Download every file a fetched claude.ai conversation refers to.

usage: python3 -I files.py <conversation.json> <out_dir>

Writes <out_dir>/files/<kind>/... and <out_dir>/files/manifest.json, which maps each file
uuid to its local path, kind, sandbox path and timestamp.
"""
import sys, os, json

sys.path.insert(0, os.path.expanduser("~/.claude/skills/claude-web-fetcher"))
from claude_web import ClaudeWeb

conv_json, out = sys.argv[1], sys.argv[2]
convo = json.load(open(conv_json))
root = os.path.join(out, "files")
os.makedirs(root, exist_ok=True)
man_path = os.path.join(root, "manifest.json")
manifest = json.load(open(man_path)) if os.path.exists(man_path) else {}


def safe(name):
    name = name.replace("/", "_").replace("\\", "_").replace("\0", "").strip()
    return name if name not in ("", ".", "..") else "file"


def stamp(ts):
    return (ts or "unknown")[:16].replace(":", "")  # 2026-10-27T1532


def ext_for(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n": return ".png"
    if b[:3] == b"\xff\xd8\xff": return ".jpg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP": return ".webp"
    if b[:6] in (b"GIF87a", b"GIF89a"): return ".gif"
    return ".bin"


def place(rel_dir, name, fid):
    d = os.path.join(root, rel_dir)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, safe(name))
    if os.path.exists(p):
        p = os.path.join(d, fid[:8] + "_" + safe(name))
    return p


def save(fid, data, dest, **meta):
    with open(dest, "wb") as f:
        f.write(data)
    manifest[fid] = {"local": os.path.relpath(dest, out), "bytes": len(data), **meta}


ok = fail = 0
errors = []
with ClaudeWeb() as c:
    refs = c.find_files(convo["uuid"], convo=convo)
    for r in refs:
        if r.file_uuid in manifest:
            continue
        if r.kind == "delivered":
            rel = os.path.join("delivered", stamp(r.created_at))
        elif r.kind == "assistant_file":
            rel = os.path.join("assistant", stamp(r.created_at))
        elif r.kind == "image":
            rel = "pasted-images"
        elif r.kind == "upload":
            rel = "uploads"
        else:
            rel = r.kind
        try:
            data = c.download_file(r)
        except Exception as e:
            fail += 1; errors.append((r.kind, r.name, r.file_uuid or r.path, str(e)[:200]))
            continue
        save(r.file_uuid or r.path, data, place(rel, r.name, r.file_uuid or "wiggle"),
             kind=r.kind, name=r.name, sandbox_path=r.path if r.kind in ("delivered", "wiggle") else None,
             created_at=r.created_at, message_uuid=r.message_uuid)
        ok += 1

    # images inside tool results (screenshots the model read)
    n = 0
    for m in convo["chat_messages"]:
        for b in m.get("content") or []:
            if b.get("type") != "tool_result":
                continue
            for cb in b.get("content") or []:
                if not (isinstance(cb, dict) and cb.get("type") == "image" and cb.get("file_uuid")):
                    continue
                n += 1
                fid = cb["file_uuid"]
                if fid in manifest:
                    continue
                try:
                    data = c.file_contents(fid)
                except Exception as e:
                    fail += 1; errors.append(("tool_image", "", fid, str(e)[:200]))
                    continue
                save(fid, data, place("tool-result-images", f"{stamp(m['created_at'])}_{fid[:8]}{ext_for(data)}", fid),
                     kind="tool_image", created_at=m["created_at"], message_uuid=m["uuid"])
                ok += 1
                if ok % 50 == 0:
                    json.dump(manifest, open(man_path, "w"), indent=1)
                    print("progress:", ok, flush=True)

json.dump(manifest, open(man_path, "w"), indent=1)
print(f"downloaded {ok}, failed {fail}, manifest entries {len(manifest)}")
for e in errors:
    print("ERR", e)
