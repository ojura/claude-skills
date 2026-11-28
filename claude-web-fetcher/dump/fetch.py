"""Fetch one conversation tree from claude.ai into <out_dir>/conversation.json and list its files.

usage: python3 -I fetch.py <conversation_uuid> <out_dir>
"""
import sys, os, json, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from layout import SKILL_DIR
sys.path.insert(0, SKILL_DIR)
from claude_web import ClaudeWeb, list_files

uuid = sys.argv[1]; out = sys.argv[2]
with ClaudeWeb() as c:
    convo = c.get_conversation(uuid)
with open(os.path.join(out, "conversation.json"), "w") as f:
    json.dump(convo, f, ensure_ascii=False, indent=1)
files = list_files(convo, uuid)       # from the tree fetched above, without a second request
print("name:", convo.get("name"))
print("model:", convo.get("model"))
print("created:", convo.get("created_at"), "updated:", convo.get("updated_at"))
print("messages:", len(convo.get("chat_messages", [])))
print("project:", (convo.get("project") or {}).get("name"))
print("files:", dict(collections.Counter(r.kind for r in files)), "(tool-result images are counted, not listed)")
for r in files:
    if r.kind != "tool_image":
        print(" ", r.kind, r.name, r.path, r.size)
