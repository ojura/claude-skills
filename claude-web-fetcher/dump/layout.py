"""Where the dump scripts find the skill, and where the rebuilt container transcripts live.

The skill's client (claude_web.py) is in the directory above dump/. The rebuilt transcripts
mirror the container's absolute paths under <dir>/container/. Claude Code keeps a session's
main transcript at /root/.claude/projects/<slug>/<session_id>.jsonl and each subagent's at
/root/.claude/projects/<slug>/<session_id>/subagents/agent-<agent_id>.jsonl, next to
agent-<agent_id>.meta.json. <slug> is the session's first working directory with every
character other than a letter or digit replaced by "-".

Session and agent ids come from the server, so they are checked before they become part of
a path: an id may hold only letters, digits, "-" and "_".

The transcript lines GET /v1/code/sessions/{id}/teleport-events returns are kept in the dump
directory at recorded_lines(<dir>); session_events.py writes the file, and
session_transcripts.py and verify_transcripts.py read it.
"""
import os
import re
import glob

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ID = re.compile(r"[A-Za-z0-9_-]+")


def checked_id(value, what="id"):
    """Return value if it can be used as one path component, otherwise raise ValueError."""
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{what} {value!r} cannot be used in a path")
    return value


def recorded_lines(d):
    return os.path.join(d, "teleport-events.jsonl")


def slug(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def projects_dir(d):
    return os.path.join(d, "container", "root", ".claude", "projects")


def main_transcript(d, cwd, session_id):
    return os.path.join(projects_dir(d), slug(cwd), checked_id(session_id, "session id") + ".jsonl")


def subagents_dir(d, cwd, session_id):
    return os.path.join(projects_dir(d), slug(cwd), checked_id(session_id, "session id"), "subagents")


def subagent_transcript(d, cwd, session_id, agent_id):
    return os.path.join(subagents_dir(d, cwd, session_id), f"agent-{checked_id(agent_id, 'agent id')}.jsonl")


def subagent_meta(d, cwd, session_id, agent_id):
    return os.path.join(subagents_dir(d, cwd, session_id), f"agent-{checked_id(agent_id, 'agent id')}.meta.json")


def find_main_transcripts(d):
    return sorted(glob.glob(os.path.join(projects_dir(d), "*", "*.jsonl")))


def find_subagent_transcripts(d):
    return sorted(glob.glob(os.path.join(projects_dir(d), "*", "*", "subagents", "agent-*.jsonl")))
