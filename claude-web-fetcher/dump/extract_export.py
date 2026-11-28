"""Find one conversation in an export's conversations.json and compare it with the live tree.

usage: python3 -I extract_export.py <conversations.json> <live conversation.json> <out.json>
"""
import sys, json, collections

allc = json.load(open(sys.argv[1]))
live = json.load(open(sys.argv[2]))
print("conversations in export:", len(allc))
ex = [c for c in allc if c["uuid"] == live["uuid"]]
if not ex:
    sys.exit("conversation not in export")
ex = ex[0]
json.dump(ex, open(sys.argv[3], "w"), ensure_ascii=False, indent=1)
print("export keys:", sorted(ex))
em = {m["uuid"]: m for m in ex["chat_messages"]}
print("export messages:", len(em), "live messages:", len(live["chat_messages"]))
print("live missing from export:", sum(1 for m in live["chat_messages"] if m["uuid"] not in em))
th = collections.Counter()
same_seq = diff_seq = 0
for m in live["chat_messages"]:
    e = em.get(m["uuid"])
    if not e:
        continue
    lt = [b.get("type") for b in m.get("content") or []]
    et = [b.get("type") for b in e.get("content") or []]
    if lt == et:
        same_seq += 1
    else:
        diff_seq += 1
        if diff_seq <= 5:
            print("block types differ", m["index"], lt[:12], et[:12])
    for b in e.get("content") or []:
        if b.get("type") == "thinking":
            th[("text" if b.get("thinking") else "empty", "sig" if b.get("signature") else "nosig")] += 1
print("block type sequence same:", same_seq, "different:", diff_seq)
print("export thinking blocks:", dict(th))
