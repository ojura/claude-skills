"""Download every file a fetched claude.ai conversation refers to.

usage: python3 -I files.py <conversation.json> <out_dir>

Writes the files under <out_dir>/files/ and lists them in <out_dir>/files/manifest.json. The
manifest maps each file's key (FileRef.key: its file uuid, or a present_files output's
sandbox path) to:

    local          the path of the file, relative to <out_dir>
    bytes          its size
    kind           the FileRef kind
    name           the file name claude.ai gives it (empty for a tool-result image)
    sandbox_path   the sandbox path, for delivered files and present_files outputs
    created_at     when it was sent or attached
    message_uuid   the claude.ai message it belongs to
    endpoint       the endpoint the bytes came from (claude_web.FILE_ENDPOINTS); files/preview
                   means a re-encoding, such as a smaller WebP, instead of the original
    media_type     the media type (claude_web.Download.media_type)

Where each kind goes:

    uploads/                      files the user attached
    pasted-images/                images the user pasted or attached
    assistant/<sent>/             files claude.ai attached to Claude's messages
    delivered/<sent>/             files Claude sent with SendUserFile, one folder per send
                                  time, so every version of a file is kept
    tool-result-images/           images inside tool results, as <sent>_<uuid prefix>.<ext>
    wiggle/<path>                 present_files outputs, under their path below
                                  /mnt/user-data/outputs

<sent> is the time to the minute, such as 2026-10-27T1532. Every name is reduced to one path
component of at most 250 bytes, which leaves room for the ".part" suffix of a file being
written within the 255-byte limit of a file name. A name that is already taken, by
another file of the manifest or by a file on disk, gets the first 8 characters of the file's
uuid in front (of a hash of the sandbox path for a present_files output), and a number
after that when it is still taken, so a file is never written over another one.

The manifest is written after every file. A run fetches the files the manifest lacks, and
those whose recorded file is missing or has a different size; run it again after an
interruption or a failed download. It exits with status 1 when a file failed.
"""
import sys, os, json, hashlib, collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from layout import SKILL_DIR
sys.path.insert(0, SKILL_DIR)
from claude_web import ClaudeWeb, image_type

# A path component may hold 255 bytes on Linux and most other file systems; a file is first
# written as <name>.part, so names are kept 5 bytes shorter.
NAME_MAX = 250

conv_json, out = sys.argv[1], sys.argv[2]
convo = json.load(open(conv_json))
root = os.path.join(out, "files")
os.makedirs(root, exist_ok=True)
man_path = os.path.join(root, "manifest.json")
try:
    manifest = json.load(open(man_path)) if os.path.exists(man_path) else {}
except ValueError as e:
    sys.exit(f"{man_path} cannot be read ({e}); move it aside to download every file again")


def write_manifest():
    tmp = man_path + ".part"
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=1)
    os.replace(tmp, man_path)


def safe(name):
    """`name` as one path component: path separators and NUL replaced, and "", "." and ".."
    replaced by "file"."""
    name = name.replace("/", "_").replace("\\", "_").replace("\0", "").strip()
    return name if name not in ("", ".", "..") else "file"


def fit(name, budget=NAME_MAX):
    """`name` cut to `budget` bytes of UTF-8. A cut name keeps its extension and gets "~" and
    a hash of the whole name before it, so two long names that share a beginning stay apart."""
    if len(name.encode()) <= budget:
        return name
    stem, ext = os.path.splitext(name)
    if len(ext.encode()) > 32:
        stem, ext = name, ""
    tag = "~" + hashlib.sha1(name.encode()).hexdigest()[:8]
    room = budget - len(tag.encode()) - len(ext.encode())
    return stem.encode()[:room].decode("utf-8", "ignore") + tag + ext


def stamp(ts):
    return (ts or "unknown")[:16].replace(":", "")  # 2026-10-27T1532


def place(r, data):
    """The directory parts and file name for a file, before any disambiguation."""
    if r.kind == "tool_image":
        return ["tool-result-images"], f"{stamp(r.created_at)}_{r.file_uuid[:8]}{image_type(data)[1] or '.bin'}"
    if r.kind == "wiggle":
        sub = r.path[len("/mnt/user-data/outputs/"):] if r.path.startswith("/mnt/user-data/outputs/") else r.path
        parts = [fit(safe(p)) for p in sub.split("/") if p not in ("", ".")]
        return ["wiggle"] + parts[:-1], (parts[-1] if parts else r.name)
    rel = {"delivered": ["delivered", stamp(r.created_at)],
           "assistant_file": ["assistant", stamp(r.created_at)],
           "image": ["pasted-images"], "upload": ["uploads"]}.get(r.kind, [r.kind])
    return rel, r.name or r.file_uuid


def choose(r, data, claimed):
    """A path relative to `out` for this file. It is the path the manifest records for this
    file, unless another file took that path in this run; so of several entries that record
    one path (an older files.py wrote such entries), the first to be downloaded gets it back.
    Otherwise it is a path that no other entry of the manifest records, that no other file
    took in this run (`claimed`), and that is free on disk."""
    own = (manifest.get(r.key) or {}).get("local")
    if own and own not in claimed and inside(own):
        return own
    parts, name = place(r, data)
    tag = (r.file_uuid or hashlib.sha1(r.path.encode()).hexdigest())[:8]
    taken = {v["local"] for k, v in manifest.items() if k != r.key} | set(claimed)
    name = safe(name)
    for n in range(1, 1000):
        prefix = "" if n == 1 else f"{tag}_" if n == 2 else f"{tag}_{n - 1}_"
        cand = os.path.relpath(os.path.join(root, *parts, prefix + fit(name, NAME_MAX - len(prefix.encode()))), out)
        if not inside(cand):
            raise ValueError(f"path {cand!r} would leave {root}")
        if cand not in taken and not os.path.lexists(os.path.join(out, cand)):
            return cand
    raise RuntimeError(f"no free name for {name!r} in {os.path.join(root, *parts)}")


def inside(rel):
    """Whether `rel`, a path relative to `out`, is inside the files directory."""
    full, top = os.path.abspath(os.path.join(out, rel)), os.path.abspath(root)
    return os.path.commonpath([full, top]) == top and full != top


def is_present(rec, shared):
    full = os.path.join(out, rec["local"])
    return rec["local"] not in shared and os.path.isfile(full) and os.path.getsize(full) == rec.get("bytes")


fetched = present = 0
errors = []
with ClaudeWeb() as c:
    refs = c.find_files(convo["uuid"], convo=convo)
    counts = collections.Counter(v["local"] for v in manifest.values())
    shared = {p for p, n in counts.items() if n > 1}        # left by an older files.py
    claimed = {}                                             # path -> key, in this run
    for r in refs:
        rec = manifest.get(r.key)
        if rec and is_present(rec, shared):
            claimed[rec["local"]] = r.key
            present += 1
            continue
        try:
            d = c.fetch_file(r)
            rel = choose(r, d.data, {p for p, k in claimed.items() if k != r.key})
            full = os.path.join(out, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full + ".part", "wb") as f:
                f.write(d.data)
            os.replace(full + ".part", full)
        except Exception as e:
            errors.append((r.kind, r.name, r.key, f"{type(e).__name__}: {e}"[:300]))
            continue
        claimed[rel] = r.key
        manifest[r.key] = {"local": rel, "bytes": len(d.data), "kind": r.kind, "name": r.name,
                           "sandbox_path": r.path if r.kind in ("delivered", "wiggle") else None,
                           "created_at": r.created_at, "message_uuid": r.message_uuid,
                           "endpoint": d.endpoint, "media_type": d.media_type}
        write_manifest()
        fetched += 1
        if fetched % 50 == 0:
            print("progress:", fetched, flush=True)

write_manifest()
print(f"files {len(refs)}: downloaded {fetched}, already present {present}, failed {len(errors)}; "
      f"manifest entries {len(manifest)}")
for e in errors:
    print("FAILED", e)
sys.exit(1 if errors else 0)
