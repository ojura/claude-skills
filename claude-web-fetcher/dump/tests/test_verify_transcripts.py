"""Tests for verify_transcripts.py on a real dump directory.

usage: python3 -I test_verify_transcripts.py <dump dir> <scratch dir>

<dump dir> holds session-events.jsonl, conversation.json, teleport-events.jsonl (written by
session_events.py) and the rebuilt files under container/. Everything the tests write goes
under <scratch dir>, which must be empty or missing. The exit status is 1 when a test fails.

1. Mutations. Each mutation from the review of the transcript splitter is applied to a copy of
   the rebuilt files, and the checker must then report a mismatch that it does not report on the
   unchanged copy, exit with status 1, and finish within 120 s. A mismatch is compared by its
   check, file, key and detail, with line numbers in the detail left out, so that a mutation is
   not counted as found only because lines moved.
2. Recorded transcripts. The lines teleport-events returned are written as the rebuilt files
   (main thread and subagents), each subagent with the meta file the events give, and the
   checker runs without the recorded lines as evidence. Its rules for parents, order,
   timestamps, line forms and the start of a subagent file must then find zero mismatches:
   these lines are what Claude Code wrote in the container, so a mismatch there is a wrong rule.
"""
import sys, os, re, json, glob, random, shutil, subprocess, collections, time

HERE = os.path.dirname(os.path.abspath(__file__))
CHECKER = os.path.join(os.path.dirname(HERE), "verify_transcripts.py")
sys.path.insert(0, os.path.dirname(HERE))
import layout, stream

INPUTS = ("session-events.jsonl", "conversation.json")
TIMEOUT = 120


def run_checker(d):
    out = os.path.join(d, "mismatches.json")
    cmd = [sys.executable, "-I", "-B", CHECKER, d, "--json", out]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, None, TIMEOUT
    bad = json.load(open(out)) if os.path.exists(out) else []
    return p.returncode, bad, time.time() - t0


def identity(b):
    return (b["check"], b["file"], b["key"], re.sub(r"line \d+", "line N", b["detail"]))


def prepare(src, d, recorded=True):
    os.makedirs(d)
    for f in INPUTS:
        os.symlink(os.path.realpath(os.path.join(src, f)), os.path.join(d, f))
    if recorded:
        os.symlink(os.path.realpath(layout.recorded_lines(src)), layout.recorded_lines(d))
    shutil.copytree(os.path.join(src, "container"), os.path.join(d, "container"), symlinks=False)


def read(f):
    return [json.loads(x) for x in open(f) if x.strip()]


def write(f, lines):
    with open(f, "w") as fh:
        for o in lines:
            fh.write(json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n")


def claude_ai_lines(src):
    """uuids of the stream's user events whose bard_message_id is a message of the claude.ai tree."""
    cm = {m["uuid"] for m in json.load(open(os.path.join(src, "conversation.json")))["chat_messages"]}
    return {e["payload"]["uuid"] for e in stream.read_events(os.path.join(src, "session-events.jsonl"))
            if e["event_type"] == "user" and (e["payload"].get("bard_message_id") in cm)}


# ---- mutations of the main file: each takes the lines and returns a description ----

def m_swap(L, ctx):
    n, i = 0, 5
    while i < len(L) - 5:
        if all(o.get("type") != "system" for o in L[i - 2:i + 4]):
            L[i], L[i + 1] = L[i + 1], L[i]
            n += 1
            i += 7
        else:
            i += 1
    return f"{n} adjacent line pairs swapped, parents unchanged"


def m_timestamps(L, ctx):
    for o in L:
        if "timestamp" in o:
            o["timestamp"] = "1999-01-01T00:00:00.000Z"
    return "every timestamp replaced"


def m_fields(L, ctx):
    n = 0
    for o in L:
        for k in ("toolUseResult", "requestId", "thinkingDisplay", "wireToolInputs", "isApiErrorMessage",
                  "cwd", "version", "sessionId", "compactMetadata"):
            if k in o:
                del o[k]
                n += 1
    return f"{n} fields deleted (toolUseResult, requestId, thinkingDisplay, wireToolInputs, isApiErrorMessage, cwd, version, sessionId, compactMetadata)"


def m_type(L, ctx):
    for o in L:
        if o.get("type") in ("user", "assistant"):
            o["type"] = "assistant" if o["type"] == "user" else "user"
    return "type swapped on every user and assistant line"


def m_attach_to_message(L, ctx):
    idx = {o["uuid"]: i for i, o in enumerate(L) if "uuid" in o}
    n = 0
    for o in L:
        if o.get("uuid") in ctx["claude_ai"]:
            u = o.get("parentUuid")
            while u is not None and u in idx and u not in ctx["claude_ai"]:
                u = L[idx[u]].get("parentUuid")
            if u is not None and u in idx and u != o.get("parentUuid"):
                o["parentUuid"] = u
                n += 1
    return f"{n} claude.ai user lines attached to the claude.ai user line above them on their chain"


def m_null(L, ctx):
    for o in L:
        if "parentUuid" in o:
            o["parentUuid"] = None
    return "every parentUuid set to null"


def m_tool_results(L, ctx):
    first, n = L[0]["uuid"], 0
    for o in L:
        if o.get("sourceToolAssistantUUID"):
            o["parentUuid"] = o["sourceToolAssistantUUID"] = first
            n += 1
    return f"{n} tool results linked to the first line"


def m_shuffle(L, ctx):
    random.Random(1).shuffle(L)
    return "lines shuffled"


def m_forward(L, ctx):
    last = L[-1]["uuid"]
    for o in L[:-1]:
        if o.get("type") == "assistant":
            o["parentUuid"] = last
    return "every assistant line's parent set to the last line"


def m_meta_and_forks(d):
    n = 0
    for f in layout.find_subagent_transcripts(d):
        meta = f[:-len(".jsonl")] + ".meta.json"
        if os.path.exists(meta):
            open(meta, "w").write("{}")
            n += 1
        L = read(f)
        if L and L[0].get("type") == "fork-context-ref":
            write(f, L[1:])
            n += 1
    return f"{n} meta files emptied or fork reference lines removed"


MUTATIONS = [("adjacent swaps", m_swap), ("timestamps", m_timestamps), ("fields deleted", m_fields),
             ("types swapped", m_type), ("claude.ai lines attached to the message above", m_attach_to_message),
             ("parents null", m_null), ("tool results to line 1", m_tool_results),
             ("meta files and fork references", None), ("shuffled", m_shuffle), ("parents point forward", m_forward)]


def test_mutations(src, scratch):
    ok = True
    base = os.path.join(scratch, "base")
    prepare(src, base)
    code, bad, secs = run_checker(base)
    if code is None:
        print(f"FAIL unchanged copy: the checker did not finish within {TIMEOUT} s")
        return False
    known = collections.Counter(identity(b) for b in bad)
    print(f"unchanged copy: exit {code}, {len(bad)} mismatches, {secs:.0f} s")
    ctx = {"claude_ai": claude_ai_lines(src)}
    main = os.path.relpath(layout.find_main_transcripts(base)[0], base)
    for name, fn in MUTATIONS:
        d = os.path.join(scratch, "mutated")
        shutil.rmtree(d, ignore_errors=True)
        prepare(src, d)
        if fn is None:
            what = m_meta_and_forks(d)
        else:
            f = os.path.join(d, main)
            L = read(f)
            what = fn(L, ctx)
            write(f, L)
        code, bad, secs = run_checker(d)
        if code is None:
            print(f"FAIL {name}: {what}; the checker did not finish within {TIMEOUT} s")
            ok = False
            continue
        new = collections.Counter(identity(b) for b in bad) - known
        by_check = collections.Counter(k[0] for k in new.elements())
        found = code == 1 and sum(new.values()) > 0
        ok &= found
        print(f"{'ok  ' if found else 'FAIL'} {name}: {what}; exit {code}, {secs:.0f} s, "
              f"{sum(new.values())} new mismatches: {dict(by_check.most_common(6))}")
    shutil.rmtree(os.path.join(scratch, "mutated"), ignore_errors=True)
    return ok


# ---- recorded transcripts as the rebuilt files ----

RULES = {"WRONG PARENT", "PARENT NOT IN THE FILE", "PARENT COMES LATER IN THE FILE", "PARENT IS THE LINE ITSELF",
         "WRONG sourceToolAssistantUUID", "OUT OF SEQUENCE ORDER", "WRITTEN BEFORE A LINE ABOVE IT",
         "QUEUED ITEM BELOW A LINE WRITTEN BEFORE IT WAS QUEUED", "AFTER THE REQUEST THAT INCLUDED IT",
         "WRONG TIMESTAMP", "TIMESTAMP FORM", "WRONG FORM", "PROMPT LINE MISSING", "FORK START MISSING",
         "WRONG LINE TYPE", "QUEUED PROMPT DIFFERS FROM ITS EVENT", "UUID WRITTEN TWICE IN THE FILE",
         "LINE IN THE WRONG FILE", "WRONG META VALUE", "META KEY MISSING", "META KEY WITHOUT A RECORD",
         "COMPACTION SUMMARY WITHOUT A BOUNDARY BEFORE IT"}


def test_recorded(src, scratch):
    d = os.path.join(scratch, "recorded")
    os.makedirs(d)
    for f in INPUTS:
        os.symlink(os.path.realpath(os.path.join(src, f)), os.path.join(d, f))
    rows = collections.defaultdict(list)
    for r in stream.read_events(layout.recorded_lines(src)):
        rows[r.get("session_agent_id") or ""].append(r["payload"])
    sys.path.insert(0, os.path.dirname(CHECKER))
    import verify_transcripts as V
    R = V.Records(d)
    for a, L in rows.items():
        if not a:
            write(_mk(layout.main_transcript(d, R.first_cwd, R.session_id)), L)
            continue
        write(_mk(layout.subagent_transcript(d, R.first_cwd, R.session_id, a)), L)
        info = R.agent_info[a]
        meta = {"agentType": info["type"], "description": info["description"], "toolUseId": info["call"]}
        if info["type"] == "fork":
            meta["isFork"] = True
        st = R.started.get(info["call"]) or {}
        if st.get("spawn_depth") is not None:
            meta["spawnDepth"] = st["spawn_depth"]
        inp = (R.calls.get(info["call"]) or {}).get("input") or {}
        meta.update({k: inp[k] for k in ("name", "model") if inp.get(k)})
        json.dump(meta, open(layout.subagent_meta(d, R.first_cwd, R.session_id, a), "w"))
    code, bad, secs = run_checker(d)
    if code is None:
        print(f"FAIL recorded transcripts: the checker did not finish within {TIMEOUT} s")
        return False
    # A recorded range that starts after a compaction begins with a line whose parent precedes the
    # range, so the rules for a file's first line do not apply to it.
    truncated = {os.path.relpath(f, d) for a, L in rows.items() if L and L[0].get("parentUuid") is not None
                 for f in [layout.subagent_transcript(d, R.first_cwd, R.session_id, a) if a
                           else layout.main_transcript(d, R.first_cwd, R.session_id)]}
    first_line = lambda b: b["file"] in truncated and b["line"] == 1 and b["check"] in (
        "WRONG PARENT", "PARENT NOT IN THE FILE", "PROMPT LINE MISSING")
    print(f"   left out: {sum(map(first_line, bad))} mismatches on the first line of the "
          f"{len(truncated)} files whose recorded lines start after a compaction")
    bad = [b for b in bad if not first_line(b)]
    counts = collections.Counter(b["check"] for b in bad)
    wrong = [b for b in bad if b["check"] in RULES]
    print(f"recorded transcripts ({sum(len(v) for v in rows.values())} lines, {secs:.0f} s): "
          f"{len(wrong)} mismatches from the rules under test")
    for b in wrong[:30]:
        print(f"   {b['check']} {b['file']}:{b['line']} {b['key']} {b['detail']}")
    print("   other checks, expected because the rows hold lines and keys that the stream lacks, "
          "and the stream holds events outside the recorded range:", dict(sorted((k, v) for k, v in counts.items() if k not in RULES)))
    return not wrong


def _mk(f):
    os.makedirs(os.path.dirname(f), exist_ok=True)
    return f


def main():
    src, scratch = sys.argv[1], sys.argv[2]
    if os.path.exists(scratch) and os.listdir(scratch):
        sys.exit(f"{scratch} is not empty")
    os.makedirs(scratch, exist_ok=True)
    ok = test_recorded(src, scratch)
    ok &= test_mutations(src, scratch)
    print("all tests passed" if ok else "SOME TESTS FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
