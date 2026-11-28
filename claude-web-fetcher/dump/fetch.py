"""Fetch one conversation tree from claude.ai into <out_dir>/conversation.json and list its files.

usage: python3 -I fetch.py <conversation_uuid> <out_dir>
"""
import sys, os, json
sys.path.insert(0, os.path.expanduser("~/.claude/skills/claude-web-fetcher"))
from claude_web import ClaudeWeb
uuid = sys.argv[1]; out = sys.argv[2]
with ClaudeWeb() as c:
    convo = c.get_conversation(uuid)
    with open(os.path.join(out, "conversation.json"), "w") as f:
        json.dump(convo, f, ensure_ascii=False, indent=1)
    files = c.find_files(uuid)
    print("name:", convo.get("name"))
    print("model:", convo.get("model"))
    print("created:", convo.get("created_at"), "updated:", convo.get("updated_at"))
    print("messages:", len(convo.get("chat_messages", [])))
    print("project:", (convo.get("project") or {}).get("name"))
    print("files:")
    for r in files:
        print(" ", r.kind, r.name, r.path, r.size)
