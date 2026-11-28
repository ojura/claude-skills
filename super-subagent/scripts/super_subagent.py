#!/usr/bin/env python3
"""Prepare Claude Code subagent files and expose workflow agents to SendMessage."""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import re
import secrets
import shlex
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple


AGENT_ID_RE = re.compile(r"^a(?:[A-Za-z0-9_-]{1,63}-)?[0-9a-f]{16}$")
WORKFLOW_ID_RE = re.compile(r"^wf_[A-Za-z0-9][A-Za-z0-9_-]*$")
DEFAULT_CALLER_DISCOVERY_TIMEOUT_SECONDS = 5.0
MAX_CALLER_DISCOVERY_TIMEOUT_SECONDS = 60.0
CALLER_DISCOVERY_POLL_INTERVAL_SECONDS = 0.025
CALLER_DISCOVERY_SETTLE_SECONDS = 0.25
CALLER_INVOCATION_MAX_AGE_SECONDS = 10.0
CALLER_INVOCATION_ENV = "SUPER_SUBAGENT_INVOCATION_ID"
CALLER_INVOCATION_RE = re.compile(r"^[0-9a-f]{32}$")
STOP_WORDS = {
    "a",
    "an",
    "and",
    "for",
    "in",
    "named",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}
FORK_BOILERPLATE = """<fork-boilerplate>
You are a worker fork. The transcript above is the parent's history: inherited reference, not your situation. You are NOT a continuation of that agent. Execute ONE directive, then stop.

Hard rules:
- Do NOT spawn subagents with the Agent tool. The "default to forking" guidance is for the parent; you ARE the fork, execute directly.
- One shot: report once and stop. No follow-up questions, no proposed next steps, no waiting for the user.

Guidelines (your directive may override any of these):
- Stay in scope. Other forks may be handling adjacent work; if you spot something outside your directive, note it in a sentence and move on.
- Open with one line restating your task, so the parent can spot scope drift at a glance.
- Be concise: as short as the answer allows, no shorter. Plain text, no preamble, no meta-commentary.
- If you committed changes, list the paths and commit hashes in your report.
</fork-boilerplate>"""
# Claude Code ends the history of one of its own forks with the boilerplate and the directive
# after this prefix. A child's copy ends the same way, so that the directive is the child's
# current task when the parent's start message arrives.
DIRECTIVE_PREFIX = "Your directive: "
# Claude Code delivers a SendMessage to a stopped agent as a message sent while the agent was
# working, to be addressed before it completes its current task. The child's copy names that task
# in its directive, and the message that starts the child says that the directive is all of it.
START_MESSAGE = "Begin your directive. It is your only task."
# The tool results that Claude Code 2.1.323 writes into the history of one of its own forks: the
# call that started the fork is answered with the first text when it is not an Agent call, and
# every other call of the same response with the second.
FORK_STARTED_RESULT = (
    "This call started a fork, and that fork is you. "
    "The call's other work and its result belong to the parent."
)
PARENT_CALL_RESULT = (
    "This is the parent's call, not yours. "
    "It may not have run yet, and its result goes to the parent."
)


class UsageError(RuntimeError):
    pass


class UnansweredCall(NamedTuple):
    tool_use_id: str
    assistant_uuid: str
    started_the_child: bool


class CopiedHistory(NamedTuple):
    """What a child's transcript takes from its source: the records to copy, the record that the
    child's own records chain from, and the calls of the copied response to answer."""
    records: list[dict[str, Any]]
    boundary_uuid: str | None
    template_record: dict[str, Any]
    dropped_records: int
    unanswered_calls: list[UnansweredCall]
    # The prompt_snapshot attachment that the source writes after the copied response, when
    # the copy lacks it, and the snapshot record it extends.
    next_prompt_snapshot: tuple[dict[str, Any], dict[str, Any]] | None = None


class PrepareInvocation(NamedTuple):
    source_id: str | None
    transcript: Path
    assistant_uuid: str
    response_id: str | None
    tool_use_id: str
    boundary_uuid: str | None
    recorded_at: float | None
    template_record: dict[str, Any] | None = None
    source_bytes: bytes | None = None
    response_offset: int = 0


class CallerSelection(NamedTuple):
    source_id: str | None
    transcript: Path
    invocation: PrepareInvocation | None
    copy: CopiedHistory | None = None
    main_reference: tuple[str, dict[str, Any]] | None = None
    # For an explicit worker source whose transcript lacks the prepare call: "main" when the call
    # is in the main transcript.
    caller: str | None = None


def description_slug(description: str) -> str:
    """Derive a readable, bounded agent name from a description."""
    ascii_text = unicodedata.normalize("NFKD", description).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", ascii_text.lower())
    useful = [word for word in words if word not in STOP_WORDS]
    chosen = (useful or words)[:5]
    slug = "-".join(chosen)[:40].strip("-")
    return slug or "agent"


def validate_agent_id(agent_id: str) -> str:
    if not AGENT_ID_RE.fullmatch(agent_id):
        raise UsageError(
            "agent id must be 'a' plus 16 lowercase hex digits, optionally preceded "
            "by a 1-63 character ASCII name and '-'"
        )
    return agent_id


def generated_agent_id(slug: str) -> str:
    # Existing Claude Code generated ids use an `a` prefix and a 16-hex suffix.
    bounded = slug[:40].rstrip("-") or "agent"
    return f"a{bounded}-{secrets.token_hex(8)}"


def find_parent_jsonl(
    *,
    parent_jsonl: str | None,
    session_id: str | None,
    projects_root: Path,
) -> tuple[Path, str]:
    if parent_jsonl:
        candidate = Path(parent_jsonl).expanduser().resolve()
        if not candidate.is_file():
            raise UsageError(f"parent transcript does not exist: {candidate}")
        inferred = candidate.stem
        if session_id and session_id != inferred:
            raise UsageError(
                f"--session-id {session_id!r} does not match transcript {inferred!r}"
            )
        return candidate, inferred

    resolved_session_id = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not resolved_session_id:
        raise UsageError(
            "cannot determine the parent session; pass --session-id or --parent-jsonl"
        )
    if "/" in resolved_session_id or resolved_session_id in {".", ".."}:
        raise UsageError(f"invalid session id: {resolved_session_id!r}")

    matches = sorted(projects_root.glob(f"*/{resolved_session_id}.jsonl"))
    if not matches:
        raise UsageError(
            f"no transcript named {resolved_session_id}.jsonl under {projects_root}"
        )
    if len(matches) > 1:
        rendered = "\n  ".join(str(item) for item in matches)
        raise UsageError(
            "the session id exists in more than one project; pass --parent-jsonl:\n"
            f"  {rendered}"
        )
    return matches[0].resolve(), resolved_session_id


def message_tool_use_ids(entry: dict[str, Any]) -> set[str]:
    if entry.get("type") != "assistant":
        return set()
    message = entry.get("message")
    if not isinstance(message, dict):
        return set()
    content = message.get("content")
    if not isinstance(content, list):
        return set()
    return {
        block["id"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "tool_use"
        and isinstance(block.get("id"), str)
    }


def message_tool_result_ids(entry: dict[str, Any]) -> set[str]:
    if entry.get("type") != "user":
        return set()
    message = entry.get("message")
    if not isinstance(message, dict):
        return set()
    content = message.get("content")
    if not isinstance(content, list):
        return set()
    return {
        block["tool_use_id"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "tool_result"
        and isinstance(block.get("tool_use_id"), str)
    }


def read_parent_reference(
    parent_jsonl: Path,
    explicit_uuid: str | None,
) -> tuple[str, dict[str, Any]]:
    """Read the requested boundary, or the last main record for a manual fork."""
    data = parent_jsonl.read_bytes()

    def find_uuid(value: str) -> tuple[int, dict[str, Any]]:
        matches = [
            (offset, record) for offset, record in matching_records(data, value, parent_jsonl)
            if record.get("uuid") == value and record.get("isSidechain") is not True
        ]
        if not matches:
            raise UsageError(f"parent UUID {value!r} is not in {parent_jsonl}")
        return matches[-1]

    if explicit_uuid is not None:
        offset, selected = find_uuid(explicit_uuid)
    else:
        end = len(data)
        selected = None
        while end > 0:
            start = data.rfind(b"\n", 0, end - 1) + 1
            line = data[start:end]
            if b'"uuid"' in line:
                records = decode_transcript_records(line, parent_jsonl, data.count(b"\n", 0, start) + 1)
                if records and isinstance(records[0].get("uuid"), str) and records[0].get("isSidechain") is not True:
                    offset, selected = start, records[0]
                    break
            end = start
        if selected is None:
            raise UsageError(f"parent transcript contains no UUID records: {parent_jsonl}")

    def pending(record: dict[str, Any], position: int) -> bool:
        for tool_id in message_tool_use_ids(record):
            if not any(
                result_offset <= position and result.get("isSidechain") is not True
                and tool_id in message_tool_result_ids(result)
                for result_offset, result in matching_records(data, tool_id, parent_jsonl)
            ):
                return True
        return False

    if pending(selected, offset):
        if explicit_uuid is not None:
            raise UsageError(f"parent UUID {explicit_uuid!r} ends at an unfinished tool call")
        parent_uuid = selected.get("parentUuid")
        if not isinstance(parent_uuid, str):
            raise UsageError("the newest parent entry is an unfinished tool call and has no usable parent")
        offset, selected = find_uuid(parent_uuid)
        if pending(selected, offset):
            raise UsageError("the parent before the newest unfinished tool call is also incomplete")
    return str(selected["uuid"]), selected


def write_bytes_exclusive(path: Path, data: bytes, mode: int = 0o600) -> None:
    created = False
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        created = True
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            os.close(descriptor)
    except BaseException:
        if created:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        raise


def fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def json_line(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def same_inode(path: Path, expected: os.stat_result) -> bool:
    try:
        actual = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return False
    return (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)


def publish_agent_files(
    subagents_directory: Path,
    agent_id: str,
    transcript_bytes: bytes,
    metadata: dict[str, Any],
) -> tuple[Path, Path]:
    subagents_directory.mkdir(parents=True, exist_ok=True)
    jsonl_path = subagents_directory / f"agent-{agent_id}.jsonl"
    meta_path = subagents_directory / f"agent-{agent_id}.meta.json"
    lock_path = subagents_directory / ".super-subagent.lock"

    with lock_path.open("a+b") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        if jsonl_path.exists() or jsonl_path.is_symlink():
            raise UsageError(f"agent transcript already exists: {jsonl_path}")
        if meta_path.exists() or meta_path.is_symlink():
            raise UsageError(f"agent metadata already exists: {meta_path}")

        nonce = secrets.token_hex(8)
        temporary_meta = subagents_directory / f".{meta_path.name}.{nonce}.tmp"
        temporary_jsonl = subagents_directory / f".{jsonl_path.name}.{nonce}.tmp"
        published: list[tuple[Path, os.stat_result]] = []
        try:
            write_bytes_exclusive(temporary_meta, json_line(metadata))
            write_bytes_exclusive(temporary_jsonl, transcript_bytes)
            for temporary, destination, label in (
                (temporary_meta, meta_path, "metadata"),
                (temporary_jsonl, jsonl_path, "transcript"),
            ):
                temporary_stat = temporary.stat(follow_symlinks=False)
                try:
                    # Hard-linking is an atomic no-replace publication on one filesystem.
                    os.link(temporary, destination)
                except FileExistsError as error:
                    raise UsageError(
                        f"agent {label} already exists: {destination}"
                    ) from error
                published.append((destination, temporary_stat))
            fsync_directory(subagents_directory)
        except BaseException:
            for destination, temporary_stat in reversed(published):
                if same_inode(destination, temporary_stat):
                    try:
                        destination.unlink()
                    except FileNotFoundError:
                        pass
            try:
                fsync_directory(subagents_directory)
            except OSError:
                pass
            raise
        finally:
            # These are private temporary files made by this invocation, not transcripts.
            for temporary in (temporary_meta, temporary_jsonl):
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
    return jsonl_path, meta_path


def fork_model_settings(args: argparse.Namespace) -> tuple[str, bool, str | None]:
    model = args.model.strip()
    if not model:
        raise UsageError("model must not be empty")
    fork_another_model = args.fork_another_model
    if model != "inherit" and not fork_another_model:
        raise UsageError(
            "use --fresh --model for a worker without inherited history; changing the "
            "model of inherited context requires --fork-another-model and cannot reuse "
            "the parent's cached prefix"
        )
    if model == "inherit" and fork_another_model:
        raise UsageError("--fork-another-model requires a non-inherit --model value")
    warning = (
        "Forking inherited context onto another model cannot reuse the parent's prompt "
        "cache. The full inherited context may be processed and cached again under the "
        "selected model; repeated model switches repeat that cost."
        if fork_another_model
        else None
    )
    return model, fork_another_model, warning


def agent_identity(args: argparse.Namespace) -> tuple[str, str, str]:
    description = args.description.strip()
    if not description:
        raise UsageError("description must not be empty")
    slug = description_slug(description)
    agent_name = args.name or slug
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", agent_name):
        raise UsageError(
            "agent name must contain only letters, digits, '-' or '_' and be at most 64 characters"
        )
    agent_id = validate_agent_id(args.agent_id) if args.agent_id else generated_agent_id(slug)
    return description, agent_name, agent_id


def read_agent_metadata(transcript_path: Path) -> dict[str, Any]:
    """The metadata file that Claude Code writes beside every agent transcript."""
    metadata_path = transcript_path.with_name(
        transcript_path.name.removesuffix(".jsonl") + ".meta.json"
    )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UsageError(f"cannot read the agent metadata {metadata_path}: {error}") from error
    if not isinstance(metadata, dict) or not isinstance(metadata.get("agentType"), str):
        raise UsageError(f"the agent metadata {metadata_path} does not name an agent type")
    return metadata


def spawn_depth(
    args: argparse.Namespace,
    source: tuple[str, dict[str, Any], Path] | None = None,
) -> int:
    """The child's spawn depth: --spawn-depth, or one deeper than its source, which is the main
    conversation at depth 0 when `source` is None and otherwise (agent id, metadata, the
    session's subagents directory)."""
    requested = args.spawn_depth
    if requested is not None:
        if requested < 0:
            raise UsageError("--spawn-depth must be non-negative")
        return requested
    if source is None:
        return 1
    return source_spawn_depth(*source) + 1


def source_spawn_depth(
    agent_id: str, metadata: dict[str, Any], subagents_directory: Path,
) -> int:
    """An agent's spawn depth, with the main conversation at 0.

    Claude Code records `spawnDepth` for the agents that the Agent tool starts, but not for a
    skill or slash command that runs as a forked agent in the foreground or for an observer. It
    starts a forked skill one level deeper than whatever ran it: the agent that the metadata names
    in `parentAgentId`, or the main conversation when `parentAgentId` is absent. An agent without a
    recorded depth is counted that way.
    """
    levels = 0
    visited: set[str] = set()
    candidates: list[tuple[str, Path]] | None = None
    while True:
        value = metadata.get("spawnDepth")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value + levels
        visited.add(agent_id)
        levels += 1
        parent_id = metadata.get("parentAgentId")
        if not isinstance(parent_id, str) or not parent_id:
            return levels
        if parent_id in visited:
            raise UsageError(f"the parentAgentId links from agent {agent_id} loop back to {parent_id}")
        if candidates is None:
            candidates = agent_transcript_candidates(subagents_directory)
        matches = [path for candidate_id, path in candidates if candidate_id == parent_id]
        if len(matches) != 1:
            raise UsageError(
                f"cannot count the spawn depth of agent {agent_id}: its metadata does not record "
                f"one, and {subagents_directory} holds {len(matches)} transcripts of its parent "
                f"{parent_id}, where it needs exactly one"
            )
        agent_id, metadata = parent_id, read_agent_metadata(matches[0])


# Metadata keys that Claude Code reads when it resumes an agent that is not a fork: whether the
# agent type is built in, the model and effort, the request shape, and whether the requests count
# as non-interactive, which picks the identity line when the prompt snapshot does not record one.
RESUME_SETTINGS = (
    "isBuiltIn", "model", "pickedEffortModel", "effort", "requestShape", "requestNonInteractive",
)


def is_fork_metadata(metadata: dict[str, Any]) -> bool:
    # Claude Code writes isFork: true for every built-in fork and resumes such an agent as a fork.
    return metadata.get("isFork") is True


def worker_child_settings(
    source_metadata: dict[str, Any], model: str, fork_another_model: bool,
) -> dict[str, Any]:
    """The agent type and resume settings of a child copied from a worker.

    The child's first request reads the source's prefix from the prompt cache only when its
    system prompt, tools and model equal those of the source's request. The prompt snapshot in
    the copy gives the child the system prompt, the identity line and the declared tools; the
    model comes from the metadata. A resumed fork runs on the model of whoever resumes it, the
    source's model only when the source is a fork too or resumes the child itself. A child of a
    worker of another type therefore takes the source's type and settings, so that it runs on the
    source's model and effort whoever starts it.
    """
    if is_fork_metadata(source_metadata):
        if fork_another_model:
            return {"agentType": "general-purpose", "model": model}
        return {"agentType": "fork", "isFork": True, "model": "inherit"}
    settings: dict[str, Any] = {"agentType": source_metadata["agentType"]}
    for key in RESUME_SETTINGS:
        if key in source_metadata:
            settings[key] = source_metadata[key]
    if fork_another_model:
        settings["model"] = model
        # It names the model that the source's effort was picked for.
        settings.pop("pickedEffortModel", None)
    return settings


def fork_message(directive: str) -> str:
    return FORK_BOILERPLATE + "\n\n" + DIRECTIVE_PREFIX + directive


def make_fork_seed(
    agent_id: str,
    session_id: str,
    parent_uuid: str | None,
    template_record: dict[str, Any],
    directive: str,
) -> dict[str, Any]:
    return make_agent_seed(agent_id, session_id, parent_uuid, template_record, fork_message(directive))


def make_agent_seed(
    agent_id: str,
    session_id: str,
    parent_uuid: str | None,
    template_record: dict[str, Any],
    text: str,
) -> dict[str, Any]:
    return make_user_record(
        agent_id, session_id, parent_uuid, template_record, [{"type": "text", "text": text}],
    )


def make_call_result(
    agent_id: str,
    session_id: str,
    parent_uuid: str | None,
    template_record: dict[str, Any],
    call: UnansweredCall,
) -> dict[str, Any]:
    """The result of a call in the copied response, in the words Claude Code uses for its forks."""
    text = FORK_STARTED_RESULT if call.started_the_child else PARENT_CALL_RESULT
    record = make_user_record(agent_id, session_id, parent_uuid, template_record, [{
        "type": "tool_result",
        "tool_use_id": call.tool_use_id,
        "content": [{"type": "text", "text": text}],
    }])
    record["sourceToolAssistantUUID"] = call.assistant_uuid
    return record


def make_prompt_snapshot(
    agent_id: str,
    parent_uuid: str | None,
    copied_snapshot: dict[str, Any],
    attachment: dict[str, Any],
) -> dict[str, Any]:
    """A prompt_snapshot record with the fields of the copied one it extends."""
    record = {
        key: value for key, value in copied_snapshot.items()
        if key not in {"uuid", "parentUuid", "timestamp", "attachment"}
    }
    record.update({
        "parentUuid": parent_uuid,
        "isSidechain": True,
        "agentId": agent_id,
        "type": "attachment",
        "attachment": attachment,
        "uuid": str(uuid.uuid4()),
        "timestamp": datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
    })
    return record


def make_user_record(
    agent_id: str,
    session_id: str,
    parent_uuid: str | None,
    template_record: dict[str, Any],
    content: list[dict[str, Any]],
) -> dict[str, Any]:
    seed: dict[str, Any] = {
        "parentUuid": parent_uuid,
        "isSidechain": True,
        "promptId": str(uuid.uuid4()),
        "agentId": agent_id,
        "type": "user",
        "message": {
            "role": "user",
            "content": content,
        },
        "uuid": str(uuid.uuid4()),
        "timestamp": datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "userType": "external",
        "entrypoint": "cli",
        "cwd": template_record.get("cwd", os.getcwd()),
        "sessionId": session_id,
    }
    for key in ("version", "gitBranch", "slug"):
        value = template_record.get(key)
        if value is not None:
            seed[key] = value
    return seed


def child_records(
    agent_id: str, session_id: str, history: CopiedHistory, directive: str,
) -> list[dict[str, Any]]:
    """The records a child's transcript gets after the copied history.

    Resuming drops an assistant record whose calls lack results, so every unanswered call of the
    copied response gets a result, followed by the prompt snapshot that the source writes after
    those results and by the fork message with the directive. The new records chain one after
    another, which leaves the fork message as the only one that is not the parent of another.
    """
    records: list[dict[str, Any]] = []
    parent_uuid = history.boundary_uuid
    for call in history.unanswered_calls:
        records.append(make_call_result(agent_id, session_id, parent_uuid, history.template_record, call))
        parent_uuid = records[-1]["uuid"]
    if history.next_prompt_snapshot is not None:
        attachment, snapshot = history.next_prompt_snapshot
        records.append(make_prompt_snapshot(agent_id, parent_uuid, snapshot, attachment))
        parent_uuid = records[-1]["uuid"]
    records.append(make_fork_seed(agent_id, session_id, parent_uuid, history.template_record, directive))
    return records


def prepare_main_agent(
    args: argparse.Namespace, selection: CallerSelection, directive: str,
) -> dict[str, Any]:
    description, agent_name, agent_id = agent_identity(args)
    model, fork_another_model, cache_warning = fork_model_settings(args)

    projects_root = Path(args.projects_root).expanduser().resolve()
    parent_jsonl, session_id = find_parent_jsonl(
        parent_jsonl=args.parent_jsonl,
        session_id=args.session_id,
        projects_root=projects_root,
    )
    if selection.main_reference is not None:
        parent_uuid, parent_record = selection.main_reference
        history = CopiedHistory([], None, parent_record, 0, [])
    elif selection.invocation is not None and selection.copy is not None:
        parent_uuid = selection.invocation.boundary_uuid
        if parent_uuid is None:
            raise UsageError("the active main prepare invocation has no parent boundary")
        history = selection.copy
    else:
        raise UsageError("caller discovery did not provide the main boundary")

    session_directory = parent_jsonl.parent / session_id
    subagents_directory = session_directory / "subagents"

    # Claude Code loads the main conversation through `parentLastUuid` up to the record before
    # the helper's response, as for its own forks, and the child's transcript holds that
    # response as the child's records, the way a fork's transcript holds the response with the
    # call that started it.
    reference = {
        "type": "fork-context-ref",
        "agentId": agent_id,
        "parentSessionId": session_id,
        "parentLastUuid": parent_uuid,
    }
    copied = [{**record, "isSidechain": True, "agentId": agent_id} for record in history.records]
    added = child_records(agent_id, session_id, history, directive)
    transcript_bytes = b"".join(json_line(record) for record in [reference, *copied, *added])
    metadata = {
        "agentType": "general-purpose" if fork_another_model else "fork",
        **({} if fork_another_model else {"isFork": True}),
        "description": description,
        "name": agent_name,
        "spawnDepth": spawn_depth(args),
        "model": model,
    }
    jsonl_path, meta_path = publish_agent_files(
        subagents_directory, agent_id, transcript_bytes, metadata
    )

    return {
        "agent_id": agent_id,
        "name": agent_name,
        "description": description,
        "mode": "fork-another-model" if fork_another_model else "fork",
        "model": model,
        **({"cache_warning": cache_warning} if cache_warning else {}),
        "parent_session_id": session_id,
        "parent_last_uuid": parent_uuid,
        "copied_response_records": len(copied),
        "answered_tool_use_ids": [call.tool_use_id for call in history.unanswered_calls],
        "jsonl": str(jsonl_path),
        "meta": str(meta_path),
        "send_message": {"to": agent_id, "message": START_MESSAGE},
    }


def decode_transcript_records(
    data: bytes, path: Path, start_line: int = 1,
) -> list[dict[str, Any]]:
    lines = data.decode("utf-8", errors="replace").split("\n")
    records: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        if not line.strip("\x00 \t\r"):
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            if index == len(lines) - 1 and not data.endswith(b"\n"):
                continue
            raise UsageError(
                f"invalid JSON in {path} at line {start_line + index}: {error}"
            ) from error
        if isinstance(record, dict):
            records.append(record)
    return records


def read_transcript_records(path: Path) -> list[dict[str, Any]]:
    return decode_transcript_records(path.read_bytes(), path)


def matching_records(
    data: bytes, token: str | re.Pattern[bytes], path: Path, start: int = 0,
) -> Iterable[tuple[int, dict[str, Any]]]:
    """Decode only rows containing the lookup token; a match is not a caller."""
    if isinstance(token, str) and not token:
        raise UsageError(f"empty lookup identifier for {path}")
    pattern = re.compile(re.escape(token.encode())) if isinstance(token, str) else token
    position = start
    while position < len(data) and (match := pattern.search(data, position)):
        offset = data.rfind(b"\n", 0, match.start()) + 1
        end = data.find(b"\n", match.end())
        end = len(data) if end < 0 else end + 1
        for record in decode_transcript_records(
            data[offset:end], path, data.count(b"\n", 0, offset) + 1
        ):
            yield offset, record
        position = end


SHELL_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
PYTHON_COMMAND_RE = re.compile(r"python(?:\d+(?:\.\d+)*)?")


SHELL_KEYWORDS = {
    "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done",
    "case", "esac", "select", "function", "{", "}",
}
# The characters that end an unquoted here-document delimiter word.
HEREDOC_WORD_END = " \t\n;&|<>()"


def construct_end(command: str, start: int) -> int | None:
    """The index after the command substitution, backquote substitution or subshell that starts at
    start, or None when it does not close. Quotes and backslashes are honoured and substitutions may
    nest; the text inside is not parsed further."""
    if command[start] == "`":
        index = start + 1
        while index < len(command):
            if command[index] == "\\":
                index += 2
                continue
            if command[index] == "`":
                return index + 1
            index += 1
        return None
    index = start + (2 if command.startswith("$(", start) else 1)
    depth = 1
    quote: str | None = None
    while index < len(command):
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = None
        elif char == "\\":
            index += 2
            continue
        elif char == "`":
            inner = construct_end(command, index)
            if inner is None:
                return None
            index = inner
            continue
        elif quote == '"':
            if char == '"':
                quote = None
            elif command.startswith("$(", index):
                depth += 1
                index += 1
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def heredoc_word(command: str, start: int) -> tuple[str, int] | None:
    """The delimiter of a here-document whose word starts at start, with its quotes removed, and the
    index after the word; None when there is no word."""
    delimiter: list[str] = []
    index = start
    quote: str | None = None
    while index < len(command):
        char = command[index]
        if quote is not None:
            if char == quote:
                quote = None
            else:
                delimiter.append(char)
        elif char in "\"'":
            quote = char
        elif char == "\\" and index + 1 < len(command):
            delimiter.append(command[index + 1])
            index += 2
            continue
        elif char in HEREDOC_WORD_END:
            break
        else:
            delimiter.append(char)
        index += 1
    if quote is not None or index == start:
        return None
    return "".join(delimiter), index


def skip_heredoc_bodies(command: str, start: int, pending: list[tuple[str, bool]]) -> int:
    """The index after the bodies of the pending here-documents, which follow the line that ends at
    start, each up to its delimiter line (with leading tabs removed for <<-). A body without its
    delimiter line runs to the end of the command, as in bash."""
    index = start
    for delimiter, strip_tabs in pending:
        while True:
            if index >= len(command):
                return len(command)
            newline = command.find("\n", index)
            line_end = len(command) if newline < 0 else newline
            line = command[index:line_end]
            index = len(command) if newline < 0 else newline + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return index


def shell_command_segments(command: str) -> list[list[str]]:
    """The simple commands of command, each a list of words as the shell splits them, with quotes kept
    until segment_invokes_prepare decodes them. Here-document bodies are skipped. A segment that holds
    a command substitution, a backquote substitution or a subshell is left out, and so is the text
    inside them: a command there is not inferred. A command with a shell keyword or a brace group, an
    unclosed quote or construct, or an unmatched parenthesis gives no segments at all."""
    segments: list[list[str]] = [[]]
    compound: set[int] = set()
    pending: list[tuple[str, bool]] = []
    word: list[str] = []
    quote: str | None = None
    index = 0

    def finish_word() -> None:
        if word:
            segments[-1].append("".join(word))
            word.clear()

    def next_segment() -> None:
        finish_word()
        if segments[-1]:
            segments.append([])

    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            if index + 1 == len(command):
                return []
            if command[index + 1] != "\n":
                word.extend(command[index:index + 2])
            index += 2
            continue
        if quote == '"' and (char == "`" or command.startswith("$(", index)):
            end = construct_end(command, index)
            if end is None:
                return []
            compound.add(len(segments) - 1)
            word.append(command[index:end])
            index = end
            continue
        if quote is not None:
            word.append(char)
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
            word.append(char)
        elif char == "#" and not word:
            newline = command.find("\n", index)
            index = len(command) if newline < 0 else newline
            continue
        elif char == "`" or char == "(" or command.startswith("$(", index):
            end = construct_end(command, index)
            if end is None:
                return []
            compound.add(len(segments) - 1)
            word.append(command[index:end])
            index = end
            continue
        elif char == ")":
            return []
        elif command.startswith("<<", index) and not command.startswith("<<<", index):
            finish_word()
            strip_tabs = command.startswith("<<-", index)
            word_start = index + (3 if strip_tabs else 2)
            while word_start < len(command) and command[word_start] in " \t":
                word_start += 1
            found = heredoc_word(command, word_start)
            if found is None:
                return []
            delimiter, index = found
            pending.append((delimiter, strip_tabs))
            segments[-1].extend(["<<-" if strip_tabs else "<<", command[word_start:index]])
            continue
        elif char in "<>" or command.startswith("&>", index):
            finish_word()
            operator = next(
                (value for value in ("<<<", "&>>", "&>", ">&", "<&", ">>", ">|", "<>")
                 if command.startswith(value, index)), char
            )
            segments[-1].append(operator)
            index += len(operator)
            continue
        elif char == "\n" and pending:
            next_segment()
            index = skip_heredoc_bodies(command, index + 1, pending)
            pending.clear()
            continue
        elif char in ";&|\n":
            next_segment()
        elif char.isspace():
            finish_word()
        else:
            word.append(char)
        index += 1
    if quote is not None:
        return []
    finish_word()
    if any(segment and segment[0] in SHELL_KEYWORDS for segment in segments):
        return []
    return [segment for number, segment in enumerate(segments) if segment and number not in compound]


def segment_invokes_prepare(
    words: list[str],
    description: str | None = None,
    invocation_id: str | None = None,
) -> bool:
    raw_words = words
    try:
        words = [shlex.split(word, posix=True)[0] for word in raw_words]
    except (ValueError, IndexError):
        return False
    assignments: dict[str, str] = {}

    def record_assignment(word: str) -> None:
        name, value = word.split("=", 1)
        assignments[name] = value

    index = 0
    while index < len(words) and SHELL_ASSIGNMENT_RE.fullmatch(raw_words[index]):
        record_assignment(words[index])
        index += 1
    while index < len(words):
        command = Path(words[index]).name
        if command in {"command", "exec"}:
            index += 1
            continue
        if command == "env":
            index += 1
            while index < len(words) and (
                words[index].startswith("-")
                or SHELL_ASSIGNMENT_RE.fullmatch(words[index])
            ):
                if SHELL_ASSIGNMENT_RE.fullmatch(words[index]):
                    record_assignment(words[index])
                index += 1
            continue
        break
    if index >= len(words):
        return False

    command = Path(words[index]).name
    prepare_index: int | None = None
    if command == "super_subagent.py":
        if index + 1 < len(words) and words[index + 1] == "prepare":
            prepare_index = index + 1
    elif PYTHON_COMMAND_RE.fullmatch(command):
        index += 1
        while index < len(words) and words[index].startswith("-"):
            if words[index] in {"-c", "-m"}:
                return False
            index += 1
        if (
            index + 1 < len(words)
            and Path(words[index]).name == "super_subagent.py"
            and words[index + 1] == "prepare"
        ):
            prepare_index = index + 1
    if prepare_index is None:
        return False
    if invocation_id is not None and assignments.get(CALLER_INVOCATION_ENV) != invocation_id:
        return False
    return description is None or description in words[prepare_index + 1 :]


def command_invokes_prepare(
    command: str,
    description: str | None = None,
    invocation_id: str | None = None,
) -> bool:
    return any(
        segment_invokes_prepare(segment, description, invocation_id)
        for segment in shell_command_segments(command)
    )


CONVERSATION_ROW = re.compile(rb'"type"\s*:\s*"(?:user|assistant)"')


def caller_owns(record: dict[str, Any], source_id: str | None) -> bool:
    """Whether a record belongs to the caller: the main conversation when source_id is None."""
    if source_id is None:
        return record.get("isSidechain") is not True
    return record.get("agentId") == source_id and record.get("isSidechain") is True


def lines_backwards(handle: Any, size: int, chunk: int) -> Iterable[tuple[int, bytes]]:
    """(offset, line) for each line of a file from the last to the first, without the newline."""
    end = size
    carry = b""
    while end > 0:
        begin = max(0, end - chunk)
        handle.seek(begin)
        block = handle.read(end - begin) + carry   # the file's bytes from begin to end + len(carry)
        parts = block.split(b"\n")
        carry = parts[0]                            # complete only once begin is 0
        position = begin + len(block)
        for part in reversed(parts[1:]):
            position -= len(part)
            yield position, part
            position -= 1
        end = begin
    yield 0, carry


class TranscriptTail:
    """The end of a transcript that can hold a caller's record, read once and then by appended bytes.

    A caller's record is no older than not_before (CALLER_INVOCATION_MAX_AGE_SECONDS before the helper
    started), and transcripts are appended in time order. So the first read starts after the newest
    line whose timestamp is older than not_before, found by reading backwards from the end, and each
    later read adds only the bytes appended since. A file last modified before not_before is not
    opened until it changes. Re-reading every file in full at each poll took 4.85 s per scan on a
    2.1 GB session (a 525 MB main transcript and 330 agent transcripts)."""

    CHUNK = 1 << 20

    def __init__(self, path: Path, not_before: float):
        self.path = path
        self.not_before = not_before
        self.start: int | None = None
        self.data = b""

    def read(self) -> bytes:
        """The tail's bytes so far. A read error propagates, as a full read's does."""
        if self.start is None and os.stat(self.path).st_mtime < self.not_before:
            return b""
        with open(self.path, "rb") as handle:
            if self.start is None:
                self.start = self.window_start(handle, os.fstat(handle.fileno()).st_size)
                handle.seek(self.start)
                self.data = handle.read()
            else:
                handle.seek(self.start + len(self.data))
                self.data += handle.read()
        return self.data

    def window_start(self, handle: Any, size: int) -> int:
        """Offset after the newest line all of whose timestamps are older than not_before, or 0.

        Lines are not decoded: the timestamps are read from the raw bytes. A record's own timestamp
        is one of those in its line, so a line is taken as old only when every timestamp in it is."""
        for offset, line in lines_backwards(handle, size, self.CHUNK):
            stamps = [line_timestamp(match) for match in TIMESTAMP_RE.finditer(line)]
            stamps = [stamp for stamp in stamps if stamp is not None]
            if stamps and max(stamps) < self.not_before:
                return min(offset + len(line) + 1, size)
        return 0


TIMESTAMP_RE = re.compile(rb'"timestamp"\s*:\s*(?:"([^"]{10,40})"|(-?[0-9]+(?:\.[0-9]+)?))')


def line_timestamp(match: re.Match[bytes]) -> float | None:
    """The time of one "timestamp" value matched in a raw transcript line: ISO 8601 text or epoch
    seconds, as record_timestamp() reads them."""
    text, number = match.group(1), match.group(2)
    if number is not None:
        return float(number)
    try:
        return datetime.fromisoformat(text.decode().replace("Z", "+00:00")).timestamp()
    except (UnicodeDecodeError, ValueError):
        return None


def active_prepare_invocations(
    path: Path,
    source_id: str | None,
    description: str,
    invocation_id: str | None = None,
    not_before: float | None = None,
    data: bytes | None = None,
) -> list[PrepareInvocation]:
    """Prepare calls in a transcript. With data (a TranscriptTail's bytes), only those bytes are
    searched, and the offsets in the result are relative to them; resolving an invocation found
    that way needs full_invocation()."""
    if data is None:
        data = path.read_bytes()

    def belongs(record: dict[str, Any]) -> bool:
        return caller_owns(record, source_id)

    invocations = []
    for offset, record in matching_records(data, invocation_id or "super_subagent.py", path):
        if record.get("type") != "assistant" or not belongs(record):
            continue
        assistant_uuid = record.get("uuid")
        message = record.get("message")
        if not isinstance(assistant_uuid, str) or not assistant_uuid or not isinstance(message, dict):
            continue
        content = message.get("content")
        if message.get("role") != "assistant" or not isinstance(content, list):
            continue
        timestamp = record_timestamp(record)
        if not_before is not None and not timestamp >= not_before:
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Bash":
                continue
            tool_id = block.get("id")
            tool_input = block.get("input")
            command = tool_input.get("command") if isinstance(tool_input, dict) else None
            if not isinstance(tool_id, str) or not tool_id or not isinstance(command, str):
                continue
            if not command_invokes_prepare(command, description, invocation_id):
                continue
            if any(
                belongs(result) and tool_id in message_tool_result_ids(result)
                for _, result in matching_records(data, tool_id, path)
            ):
                continue
            response_id = message.get("id")
            response_id = response_id if isinstance(response_id, str) and response_id else None
            group = [
                (position, member) for position, member in matching_records(data, response_id or assistant_uuid, path)
                if member.get("type") == "assistant" and belongs(member)
                and isinstance(member.get("message"), dict) and (
                    member["message"].get("id") == response_id
                    if response_id is not None else member.get("uuid") == assistant_uuid
                )
            ]
            if not group:
                raise UsageError(f"could not locate response {response_id or assistant_uuid!r} in {path}")
            group_start, first = group[0]
            group_end = data.find(b"\n", group[-1][0])
            group_end = len(data) if group_end < 0 else group_end + 1
            later = [
                candidate for _, candidate in matching_records(data, CONVERSATION_ROW, path, group_end)
                if belongs(candidate)
            ]
            if any(candidate.get("type") == "assistant"
                   and isinstance(candidate.get("message"), dict)
                   and candidate["message"].get("stop_reason") is not None for candidate in later):
                continue
            if invocation_id is None and any(
                candidate.get("type") == "user" and not message_tool_result_ids(candidate) for candidate in later
            ):
                continue
            boundary_uuid = first.get("parentUuid")
            if boundary_uuid is not None and not isinstance(boundary_uuid, str):
                continue
            invocations.append(PrepareInvocation(
                source_id, path, assistant_uuid, response_id, tool_id, boundary_uuid,
                None if timestamp == float("-inf") else timestamp,
                first, data, group_start,
            ))
    return invocations


def ordered_tool_use_ids(entry: dict[str, Any]) -> list[str]:
    if entry.get("type") != "assistant":
        return []
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [
        block["id"] for block in content
        if isinstance(block, dict) and block.get("type") == "tool_use"
        and isinstance(block.get("id"), str)
    ]


def helper_response_copy(
    tail: list[dict[str, Any]], invocation: PrepareInvocation,
) -> tuple[list[dict[str, Any]], list[UnansweredCall]]:
    """The records of the caller's response that the child's copy keeps, and its calls that have
    no result in them.

    The copy keeps every record written from the start of the response through the helper
    call's record, so the child sees the call that created it. Of the records written after
    the helper call, it keeps the rest of the same response, the results of its calls and any
    record that one of these names as its parent. Claude Code writes each block of a response
    as its own record and each result as its own record linked to its call, and calls that run
    in parallel can have their results written after later calls. The returned calls are in
    the order the response made them, the helper call marked as the one that started the child.
    """
    helper = next(
        (n for n, record in enumerate(tail) if record.get("uuid") == invocation.assistant_uuid), None,
    )
    if helper is None:
        return [], []

    def belongs(record: dict[str, Any]) -> bool:
        return caller_owns(record, invocation.source_id)

    def in_response(record: dict[str, Any]) -> bool:
        message = record.get("message")
        if record.get("type") != "assistant" or not belongs(record) or not isinstance(message, dict):
            return False
        if invocation.response_id is not None:
            return message.get("id") == invocation.response_id
        return record.get("uuid") == invocation.assistant_uuid

    calls: dict[str, str] = {}
    for record in tail:
        if in_response(record) and isinstance(record.get("uuid"), str):
            for tool_id in ordered_tool_use_ids(record):
                calls.setdefault(tool_id, record["uuid"])
    later = tail[helper + 1:]
    keep = [
        in_response(record) or (
            record.get("type") == "user" and belongs(record)
            and bool(results := message_tool_result_ids(record)) and results <= calls.keys()
        )
        for record in later
    ]
    positions = {record["uuid"]: n for n, record in reversed(list(enumerate(later)))
                 if isinstance(record.get("uuid"), str)}
    pending = [n for n, flag in enumerate(keep) if flag]
    while pending:
        parent = later[pending.pop()].get("parentUuid")
        n = positions.get(parent) if isinstance(parent, str) else None
        if n is not None and not keep[n]:
            keep[n] = True
            pending.append(n)
    kept = tail[:helper + 1] + [record for record, flag in zip(later, keep) if flag]
    answered = {tool_id for record in kept for tool_id in message_tool_result_ids(record)}
    return kept, [
        UnansweredCall(tool_id, assistant_uuid, tool_id == invocation.tool_use_id)
        for tool_id, assistant_uuid in calls.items() if tool_id not in answered
    ]


def next_prompt_snapshot(
    data: bytes, path: Path, end: int, helper: dict[str, Any], source_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The prompt_snapshot attachment that the source writes after the response that called the
    helper, with the snapshot record it extends; None when the source's latest snapshot already
    holds it. `end` is where that response starts in `data`.

    Claude Code takes the system prompt, the identity line at its head and the declared tools of
    an agent's requests from the latest prompt_snapshot attachment in the agent's history. An
    agent's first snapshot holds the system prompt only. Once the tool calls of a response have
    finished, Claude Code writes the snapshot again with the identity line its request sent
    (`cliPrefix`) and the tools it declared, so the helper, which runs inside such a call, never
    finds the snapshot of its own response. The request records of that response hold both
    values: the request's `api-request-shape` lists the identity line as its first system block
    and the tools as sent. The snapshot records the tools that have an input schema and are not
    deferred, in the order sent, each with its description and its definition as the schema.
    Claude Code checks the identity line against the ones it knows when it reads the snapshot.
    Only the rows holding these records are decoded.
    """
    def last(token: str, keep: Any) -> dict[str, Any] | None:
        found = None
        for offset, record in matching_records(data, token, path):
            if offset >= end:
                break
            if keep(record):
                found = record
        return found

    snapshot = last("prompt_snapshot", lambda record: (
        record.get("type") == "attachment" and caller_owns(record, source_id)
        and isinstance(record.get("attachment"), dict)
        and record["attachment"].get("type") == "prompt_snapshot"))
    request_id = helper.get("requestRef")
    request = last(request_id, lambda record: (
        record.get("type") == "api-request" and record.get("id") == request_id
    )) if isinstance(request_id, str) and request_id else None
    shape_hash = request.get("shapeHash") if request is not None else None
    shape_record = last(shape_hash, lambda record: (
        record.get("type") == "api-request-shape" and record.get("shapeHash") == shape_hash
    )) if isinstance(shape_hash, str) and shape_hash else None
    shape = shape_record.get("shape") if shape_record is not None else None
    if snapshot is None or not isinstance(shape, dict):
        return None
    system = shape.get("system")
    tools = shape.get("tools")
    if not isinstance(system, list) or not isinstance(tools, list):
        return None
    attachment = copy.deepcopy(snapshot["attachment"])
    recorded = attachment.get("tools")
    recorded = recorded if isinstance(recorded, list) else []
    known = {entry.get("name") for entry in recorded if isinstance(entry, dict)}
    declared = [
        {"name": tool["name"], "description": tool.get("description") or "", "schema": tool}
        for tool in tools
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        and "input_schema" in tool and tool.get("defer_loading") is not True
        and tool["name"] not in known
    ]
    head = system[0] if system and isinstance(system[0], dict) else {}
    cli_prefix = head.get("text") if "cliPrefix" not in attachment else None
    if not declared and not isinstance(cli_prefix, str):
        return None
    if declared:
        attachment["tools"] = recorded + copy.deepcopy(declared)
    if isinstance(cli_prefix, str):
        attachment["cliPrefix"] = cli_prefix
    return attachment, snapshot


def resolved_invocation(invocation: PrepareInvocation) -> CallerSelection:
    """The history a child of the invocation's caller copies.

    A child of a worker copies the worker's records before the helper's response and the
    response itself. A child of the main conversation loads the main records before the response
    through its fork-context-ref and copies the response. Either way the response is kept through
    the helper call, as Claude Code keeps the response with the call that starts one of its forks.
    """
    assert invocation.source_bytes is not None
    data = invocation.source_bytes
    offset = invocation.response_offset
    tail = decode_transcript_records(data[offset:], invocation.transcript, data.count(b"\n", 0, offset) + 1)
    kept, unanswered = helper_response_copy(tail, invocation)
    prefix = (
        decode_transcript_records(data[:offset], invocation.transcript)
        if invocation.source_id is not None else []
    )
    chained = [record for record in kept if isinstance(record.get("uuid"), str)]
    boundary_uuid = chained[-1]["uuid"] if chained else invocation.boundary_uuid
    helper = next(
        (record for record in kept if record.get("uuid") == invocation.assistant_uuid), None,
    )
    template = helper if helper is not None else invocation.template_record or {}
    history = CopiedHistory(
        prefix + kept, boundary_uuid, template, len(tail) - len(kept), unanswered,
        next_prompt_snapshot(data, invocation.transcript, offset, helper, invocation.source_id)
        if helper is not None else None,
    )
    return CallerSelection(invocation.source_id, invocation.transcript, invocation, history)


def agent_id_from_filename(path: Path) -> str:
    name = path.name
    if not name.startswith("agent-") or not name.endswith(".jsonl"):
        raise UsageError(f"not an agent transcript name: {path}")
    return validate_agent_id(name[len("agent-") : -len(".jsonl")])


def agent_transcript_candidates(
    subagents_directory: Path,
) -> list[tuple[str, Path]]:
    paths = [
        *sorted(subagents_directory.glob("agent-*.jsonl")),
        *sorted(subagents_directory.glob("workflows/wf_*/agent-*.jsonl")),
    ]
    candidates: list[tuple[str, Path]] = []
    seen: set[tuple[str, Path]] = set()
    for transcript in paths:
        if not transcript.is_file():
            continue
        try:
            agent_id = agent_id_from_filename(transcript)
        except UsageError:
            continue
        try:
            resolved = transcript.resolve(strict=True)
        except OSError:
            continue
        key = (agent_id, resolved)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((agent_id, transcript))
    return candidates


def select_unique_agent(
    matches: list[tuple[str, Path]], option: str
) -> tuple[str, Path]:
    if len(matches) != 1:
        rendered = ", ".join(f"{agent_id}:{path}" for agent_id, path in matches)
        raise UsageError(
            f"{option} matched {rendered or 'none'}; pass an unambiguous --from-agent-id"
        )
    return matches[0]


def source_agent_from_options(
    args: argparse.Namespace,
    candidates: list[tuple[str, Path]],
) -> tuple[str, Path] | None:
    if args.from_agent_id:
        source_id = validate_agent_id(args.from_agent_id)
        return select_unique_agent(
            [candidate for candidate in candidates if candidate[0] == source_id],
            "--from-agent-id",
        )
    if args.from_agent_name:
        matches: list[tuple[str, Path]] = []
        for agent_id, transcript in candidates:
            metadata_path = transcript.with_name(f"agent-{agent_id}.meta.json")
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(metadata, dict) and metadata.get("name") == args.from_agent_name:
                matches.append((agent_id, transcript))
        return select_unique_agent(matches, f"--from-agent-name {args.from_agent_name!r}")
    return None


def caller_invocation_id(required: bool = False) -> str | None:
    value = os.environ.get(CALLER_INVOCATION_ENV)
    if value is None:
        if required:
            raise UsageError(
                "automatic caller detection requires the invocation id supplied by "
                "the super-subagent skill; otherwise pass --from-main or "
                "--from-agent-id"
            )
        return None
    if not CALLER_INVOCATION_RE.fullmatch(value):
        raise UsageError(
            f"{CALLER_INVOCATION_ENV} must contain 32 lowercase hex digits"
        )
    return value


def caller_discovery_timeout(args: argparse.Namespace) -> float:
    timeout = float(args.caller_discovery_timeout)
    if not 0 < timeout <= MAX_CALLER_DISCOVERY_TIMEOUT_SECONDS:
        raise UsageError(
            "--caller-discovery-timeout must be greater than zero and at most "
            f"{MAX_CALLER_DISCOVERY_TIMEOUT_SECONDS:g} seconds"
        )
    return timeout


def settled_invocations(
    scan: Callable[[], list[PrepareInvocation]], timeout: float
) -> list[PrepareInvocation]:
    """scan()'s invocations once they have stayed the same for CALLER_DISCOVERY_SETTLE_SECONDS, else
    what it finds when timeout seconds have passed. The Bash child can begin before the transcript
    writer publishes the assistant tool_use that identifies its caller."""
    deadline = time.monotonic() + timeout
    stable_signature: tuple[tuple[str, str], ...] | None = None
    stable_since: float | None = None
    while True:
        invocations = scan()
        now = time.monotonic()
        signature = tuple(
            sorted((invocation.source_id or "", invocation.tool_use_id) for invocation in invocations)
        )
        if invocations:
            if signature != stable_signature:
                stable_signature = signature
                stable_since = now
            if stable_since is not None and now - stable_since >= CALLER_DISCOVERY_SETTLE_SECONDS:
                return invocations
        else:
            stable_signature = None
            stable_since = None
        remaining = deadline - now
        if remaining <= 0:
            return invocations
        time.sleep(min(CALLER_DISCOVERY_POLL_INTERVAL_SECONDS, remaining))


def main_prepare_invocations(
    parent_jsonl: Path,
    description: str,
    invocation_id: str | None,
    started_after: float,
    data: bytes,
) -> list[PrepareInvocation]:
    """The prepare call with this invocation id in the main transcript's tail. A transcript that
    cannot be read gives none: it only tells who the caller is."""
    try:
        return active_prepare_invocations(parent_jsonl, None, description, invocation_id, started_after, data)
    except (OSError, UsageError):
        return []


def full_invocation(
    invocation: PrepareInvocation,
    description: str,
    invocation_id: str | None,
    not_before: float | None,
) -> PrepareInvocation:
    """An invocation found in a TranscriptTail, scanned again in its whole transcript: resolving it
    copies the history before the call and looks back for the latest prompt snapshot."""
    for candidate in active_prepare_invocations(
        invocation.transcript, invocation.source_id, description, invocation_id, not_before,
    ):
        if candidate.tool_use_id == invocation.tool_use_id:
            return candidate
    raise UsageError(f"prepare call {invocation.tool_use_id} is no longer active in {invocation.transcript}")


def copy_end_report(args: argparse.Namespace, selection: CallerSelection) -> dict[str, Any]:
    """Where the child's copy of its source ends, and where the prepare call was found, for the output.

    A child of a stopped worker that the main conversation or another agent prepares ends with the
    worker's last message, since its prepare call is not in the worker's transcript."""
    call = "the prepare call that created the child"
    if selection.source_id is None:
        if selection.main_reference is not None:
            boundary = ("the main record that --parent-last-uuid gives" if args.parent_last_uuid
                        else "the main conversation's last complete record")
            return {"copy_ends_with": boundary, "copy_end_uuid": selection.main_reference[0]}
        return {"copy_ends_with": call, "copy_end_uuid": selection.invocation.assistant_uuid,
                "prepare_call_in": "main"}
    if selection.invocation is not None:
        return {"copy_ends_with": call, "copy_end_uuid": selection.invocation.assistant_uuid,
                "prepare_call_in": "source"}
    if caller_invocation_id() is None:
        where = f"not looked for: {CALLER_INVOCATION_ENV} is not set"
    elif selection.caller is not None:
        where = selection.caller
    else:
        where = "not found in the source's or the main transcript within the discovery wait"
    return {"copy_ends_with": "the source's last message",
            "copy_end_uuid": selection.copy.boundary_uuid if selection.copy else None,
            "prepare_call_in": where}


def discover_prepare_caller(
    args: argparse.Namespace,
    parent_jsonl: Path,
    subagents_directory: Path,
) -> CallerSelection:
    if args.from_main:
        return CallerSelection(
            None, parent_jsonl, None,
            main_reference=read_parent_reference(parent_jsonl, args.parent_last_uuid),
        )

    transcript_candidates = agent_transcript_candidates(subagents_directory)
    selected = source_agent_from_options(args, transcript_candidates)
    if selected is not None:
        # An explicit source: --from-agent-id or --from-agent-name.
        source_id, source_path = selected
        invocation_id = caller_invocation_id()
        started_wall = time.time()
        not_before = started_wall - CALLER_INVOCATION_MAX_AGE_SECONDS
        caller = None
        tails: dict[Path, TranscriptTail] = {}

        def tail(transcript: Path) -> bytes:
            return tails.setdefault(transcript, TranscriptTail(transcript, not_before)).read()

        def scan_source() -> list[PrepareInvocation]:
            return active_prepare_invocations(
                source_path, source_id, args.description, invocation_id, None, tail(source_path),
            )

        def scan_callers() -> list[PrepareInvocation]:
            # The call record is in the caller's transcript: the source's own, or the main
            # transcript when the main conversation prepares a child of a stopped worker. Other
            # agents' transcripts are not read; a call made by another agent counts as not found.
            return scan_source() or main_prepare_invocations(
                parent_jsonl, args.description, invocation_id, not_before, tail(parent_jsonl),
            )

        # With the invocation id, wait for the call record as automatic detection does. The copy ends
        # with the call only when the source made it; without the id there is no call to look for.
        found = (settled_invocations(scan_callers, caller_discovery_timeout(args))
                 if invocation_id is not None else scan_source())
        invocations = [invocation for invocation in found if invocation.source_id == source_id]
        elsewhere = [invocation for invocation in found if invocation.source_id != source_id]
        if not invocations and elsewhere:
            caller = elsewhere[0].source_id or "main"
        if len(invocations) > 1:
            raise UsageError(f"multiple active prepare invocations in {source_path}")
        invocation = invocations[0] if invocations else None
        if invocation is not None:
            return resolved_invocation(full_invocation(invocation, args.description, invocation_id, None))
        else:
            records = read_transcript_records(source_path)
            last_message = next(
                (record for record in reversed(records)
                 if record.get("type") in {"user", "assistant"}
                 and isinstance(record.get("uuid"), str)
                 and record.get("agentId") == source_id
                 and record.get("isSidechain") is True),
                None,
            )
            if last_message is None:
                raise UsageError(f"source agent {source_id} has no sidechain messages")
            history = CopiedHistory(records, last_message["uuid"], last_message, 0, [])
        return CallerSelection(source_id, source_path, invocation, history, caller=caller)

    invocation_id = caller_invocation_id(required=True)
    timeout = caller_discovery_timeout(args)
    started_wall = time.time()
    not_before = started_wall - CALLER_INVOCATION_MAX_AGE_SECONDS
    read_errors: dict[Path, str] = {}
    tails: dict[Path, TranscriptTail] = {}

    def scan_transcript(path: Path, source_id: str | None) -> list[PrepareInvocation]:
        try:
            data = tails.setdefault(path, TranscriptTail(path, not_before)).read()
            found = active_prepare_invocations(
                path, source_id, args.description, invocation_id, not_before, data,
            )
        except (OSError, UsageError) as error:
            read_errors[path] = (
                str(error) if isinstance(error, UsageError)
                else f"could not read transcript {path}: {error}"
            )
            return []
        read_errors.pop(path, None)
        return found

    def scan_all() -> list[PrepareInvocation]:
        found = scan_transcript(parent_jsonl, None)
        for source_id, transcript in agent_transcript_candidates(subagents_directory):
            found.extend(scan_transcript(transcript, source_id))
        return found

    invocations = settled_invocations(scan_all, timeout)

    if not invocations and read_errors:
        raise UsageError(
            "could not identify the caller; transcript read failures:\n"
            + "\n".join(read_errors.values())
        )
    if len(invocations) != 1:
        labels = [invocation.source_id or "main" for invocation in invocations]
        rendered = ", ".join(labels) if labels else "none"
        raise UsageError(
            "could not identify one caller from its active prepare invocation "
            f"(candidates: {rendered}); pass --from-main or --from-agent-id"
        )
    invocation = full_invocation(invocations[0], args.description, invocation_id, not_before)
    if invocation.source_id is None and args.parent_last_uuid is not None:
        return CallerSelection(
            None, parent_jsonl, invocation,
            main_reference=read_parent_reference(parent_jsonl, args.parent_last_uuid),
        )
    return resolved_invocation(invocation)


def record_timestamp(record: dict[str, Any]) -> float:
    value = record.get("timestamp")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return float("-inf")


def copy_worker_records(
    records: list[dict[str, Any]], source_id: str, target_id: str,
) -> list[dict[str, Any]]:
    # Agent loading filters by agentId, including fork-context-ref and content
    # replacements. UUIDs are scoped to that file; retain them and every link.
    copied = copy.deepcopy(records)
    for record in copied:
        if record.get("agentId") == source_id:
            record["agentId"] = target_id
    return copied


def prepare_worker_agent(
    args: argparse.Namespace,
    source_id: str,
    source_path: Path,
    history: CopiedHistory,
    directive: str,
) -> dict[str, Any]:
    description, agent_name, agent_id = agent_identity(args)
    model, fork_another_model, cache_warning = fork_model_settings(args)
    projects_root = Path(args.projects_root).expanduser().resolve()
    parent_jsonl, session_id = find_parent_jsonl(
        parent_jsonl=args.parent_jsonl,
        session_id=args.session_id,
        projects_root=projects_root,
    )
    subagents_directory = parent_jsonl.parent / session_id / "subagents"
    if source_id == agent_id:
        raise UsageError("source and target agent ids must differ")

    copied = copy_worker_records(history.records, source_id, agent_id)
    reference = next(
        (record for record in reversed(copied)
         if record.get("type") == "fork-context-ref" and record.get("agentId") == agent_id),
        None,
    )
    boundary_records = child_records(agent_id, session_id, history, directive)
    target_records = copied + boundary_records
    transcript_bytes = b"".join(json_line(record) for record in target_records)
    source_metadata = read_agent_metadata(source_path)
    settings = worker_child_settings(source_metadata, model, fork_another_model)
    metadata = {
        **settings,
        "description": description,
        "name": agent_name,
        "spawnDepth": spawn_depth(args, (source_id, source_metadata, subagents_directory)),
        "parentAgentId": source_id,
    }
    jsonl_path, meta_path = publish_agent_files(
        subagents_directory, agent_id, transcript_bytes, metadata
    )
    return {
        "agent_id": agent_id,
        "name": agent_name,
        "description": description,
        "mode": "fork-another-model" if fork_another_model else "fork",
        "agent_type": settings["agentType"],
        "model": settings.get("model", model),
        **({"cache_warning": cache_warning} if cache_warning else {}),
        "source_agent_id": source_id,
        "copied_sidechain_records": sum(record.get("type") != "fork-context-ref" for record in copied),
        "snapshot_boundary_records": len(boundary_records),
        "dropped_active_records": history.dropped_records,
        "answered_tool_use_ids": [call.tool_use_id for call in history.unanswered_calls],
        "parent_session_id": session_id,
        "parent_last_uuid": (
            reference.get("parentLastUuid") if reference is not None else None
        ),
        "jsonl": str(jsonl_path),
        "meta": str(meta_path),
        "send_message": {"to": agent_id, "message": START_MESSAGE},
    }


def prepare_fresh_agent(
    args: argparse.Namespace, parent_jsonl: Path, session_id: str,
) -> dict[str, Any]:
    if args.parent_last_uuid or args.from_main or args.from_agent_id or args.from_agent_name:
        raise UsageError("--fresh cannot select inherited history")
    if args.fork_another_model:
        raise UsageError("--fresh does not use --fork-another-model")
    model = args.model.strip()
    if not model or model == "inherit":
        raise UsageError("--fresh requires an explicit --model")
    description, agent_name, agent_id = agent_identity(args)
    seed = make_agent_seed(
        agent_id, session_id, None, {},
        "You are a fresh worker. Your assignment follows in the next message.",
    )
    metadata = {
        "agentType": "general-purpose",
        "description": description,
        "name": agent_name,
        "spawnDepth": spawn_depth(args),
        "model": model,
    }
    jsonl_path, meta_path = publish_agent_files(
        parent_jsonl.parent / session_id / "subagents", agent_id,
        json_line(seed), metadata,
    )
    return {
        "agent_id": agent_id,
        "name": agent_name,
        "description": description,
        "mode": "fresh",
        "model": model,
        "parent_session_id": session_id,
        "jsonl": str(jsonl_path),
        "meta": str(meta_path),
        "send_message": {"to": agent_id, "message": "<directive>"},
    }


def prepare_agent(args: argparse.Namespace) -> dict[str, Any]:
    projects_root = Path(args.projects_root).expanduser().resolve()
    parent_jsonl, session_id = find_parent_jsonl(
        parent_jsonl=args.parent_jsonl,
        session_id=args.session_id,
        projects_root=projects_root,
    )
    if args.fresh:
        if args.directive is not None or args.directive_file is not None:
            raise UsageError("--fresh takes its assignment by SendMessage, not --directive")
        return prepare_fresh_agent(args, parent_jsonl, session_id)
    directive = read_directive(args)
    subagents_directory = parent_jsonl.parent / session_id / "subagents"
    selection = discover_prepare_caller(args, parent_jsonl, subagents_directory)
    copy_end = copy_end_report(args, selection)
    if selection.source_id is None:
        return {**prepare_main_agent(args, selection, directive), **copy_end}
    if args.parent_last_uuid:
        raise UsageError("--parent-last-uuid is valid only when preparing from main")
    if selection.copy is None:
        raise UsageError("caller discovery did not provide the worker's history")
    return {**prepare_worker_agent(
        args,
        selection.source_id,
        selection.transcript,
        selection.copy,
        directive,
    ), **copy_end}


def read_directive(args: argparse.Namespace) -> str:
    """The child's directive, from --directive or from the file --directive-file names."""
    if args.directive is not None:
        directive = args.directive
    elif args.directive_file is not None:
        try:
            directive = Path(args.directive_file).expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise UsageError(f"cannot read --directive-file {args.directive_file}: {error}") from error
    else:
        raise UsageError(
            "a child needs its directive: pass --directive TEXT or --directive-file PATH; the "
            "copy ends with it, and SendMessage only starts the child"
        )
    if not directive.strip():
        raise UsageError("the directive must not be empty")
    return directive.strip("\n")


def workflow_directory(
    workflow: str,
    subagents_directory: Path,
) -> Path:
    workflow_root = (subagents_directory / "workflows").resolve()
    supplied = Path(workflow).expanduser()
    if supplied.is_absolute() or "/" in workflow:
        candidate = supplied.resolve()
    else:
        if not WORKFLOW_ID_RE.fullmatch(workflow):
            raise UsageError(
                "workflow must be a wf_* run id or a path to its agent directory"
            )
        candidate = (workflow_root / workflow).resolve()
    if not candidate.is_dir():
        raise UsageError(f"workflow agent directory does not exist: {candidate}")
    if candidate.parent != workflow_root or not WORKFLOW_ID_RE.fullmatch(candidate.name):
        raise UsageError(
            "workflow agent directory must belong to the selected parent session: "
            f"{candidate}"
        )
    return candidate


def source_agent_ids(source_directory: Path) -> list[str]:
    result = []
    for transcript in sorted(source_directory.glob("agent-*.jsonl")):
        agent_id = transcript.name[len("agent-") : -len(".jsonl")]
        result.append(validate_agent_id(agent_id))
    if not result:
        raise UsageError(f"workflow has no agent transcripts: {source_directory}")
    return result


def main_transcript_uuids(parent_jsonl: Path) -> set[str]:
    return {
        str(record["uuid"])
        for record in read_transcript_records(parent_jsonl)
        if isinstance(record.get("uuid"), str)
        and record.get("isSidechain") is not True
    }


def validate_workflow_agent(
    source_directory: Path,
    agent_id: str,
    session_id: str,
    parent_uuids: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    transcript_path = source_directory / f"agent-{agent_id}.jsonl"
    metadata_path = source_directory / f"agent-{agent_id}.meta.json"
    if not metadata_path.is_file():
        raise UsageError(f"workflow agent has no metadata file: {metadata_path}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise UsageError(f"cannot read workflow metadata {metadata_path}: {error}") from error
    if not isinstance(metadata, dict):
        raise UsageError(f"workflow metadata is not a JSON object: {metadata_path}")

    records = read_transcript_records(transcript_path)
    sidechain_records = [
        record
        for record in records
        if record.get("agentId") == agent_id
        and record.get("isSidechain") is True
        and isinstance(record.get("uuid"), str)
        and record_timestamp(record) != float("-inf")
    ]
    if not sidechain_records:
        raise UsageError(
            "workflow agent transcript has no exact-ID sidechain record with a "
            f"parseable timestamp: {transcript_path}"
        )

    latest = max(sidechain_records, key=record_timestamp)
    records_by_uuid = {
        str(record["uuid"]): record
        for record in records
        if isinstance(record.get("uuid"), str)
    }
    current = latest
    visited: set[str] = set()
    while isinstance(current.get("parentUuid"), str):
        current_uuid = str(current["uuid"])
        if current_uuid in visited:
            raise UsageError(
                f"workflow agent parent chain contains a cycle: {transcript_path}"
            )
        visited.add(current_uuid)
        parent_uuid = str(current["parentUuid"])
        parent = records_by_uuid.get(parent_uuid)
        if parent is None:
            raise UsageError(
                "workflow agent's latest timestamped sidechain record has a missing "
                f"parent UUID: {transcript_path}"
            )
        current = parent

    references = [
        record for record in records if record.get("type") == "fork-context-ref"
    ]
    for reference in references:
        if reference.get("agentId") != agent_id:
            raise UsageError(
                f"workflow fork reference has the wrong agent id in {transcript_path}"
            )
        if reference.get("parentSessionId") != session_id:
            raise UsageError(
                f"workflow fork belongs to another parent session: {transcript_path}"
            )
        parent_uuid = reference.get("parentLastUuid")
        if not isinstance(parent_uuid, str) or parent_uuid not in parent_uuids:
            raise UsageError(
                f"workflow fork references a missing parent UUID in {transcript_path}"
            )

    return metadata, records


def same_symlink(destination: Path, source: Path) -> bool:
    return destination.is_symlink() and destination.resolve() == source.resolve()


def expected_override_metadata(metadata: dict[str, Any], model: str) -> bytes:
    overridden = copy.deepcopy(metadata)
    overridden["model"] = model
    if is_fork_metadata(overridden):
        overridden.pop("isFork", None)
        overridden["agentType"] = "general-purpose"
    return json_line(overridden)


def regular_file_has_bytes(path: Path, expected: bytes) -> bool:
    try:
        if not path.is_file() or path.is_symlink():
            return False
        actual = path.read_bytes()
    except OSError:
        return False
    if actual == expected:
        return True
    try:
        return json.loads(actual) == json.loads(expected)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False


def link_workflow_agents(args: argparse.Namespace) -> dict[str, Any]:
    model_override = args.model.strip() if args.model is not None else None
    if args.model is not None and not model_override:
        raise UsageError("model override must not be empty")

    projects_root = Path(args.projects_root).expanduser().resolve()
    parent_jsonl, session_id = find_parent_jsonl(
        parent_jsonl=args.parent_jsonl,
        session_id=args.session_id,
        projects_root=projects_root,
    )
    subagents_directory = parent_jsonl.parent / session_id / "subagents"
    subagents_directory.mkdir(parents=True, exist_ok=True)
    source_directory = workflow_directory(args.workflow, subagents_directory)
    parent_uuids = main_transcript_uuids(parent_jsonl)

    available_ids = source_agent_ids(source_directory)
    selected_ids = args.agent_id or available_ids
    unknown = sorted(set(selected_ids) - set(available_ids))
    if unknown:
        raise UsageError(
            "workflow does not contain: " + ", ".join(unknown)
        )

    operations: list[dict[str, Any]] = []
    for agent_id in selected_ids:
        source_jsonl = source_directory / f"agent-{agent_id}.jsonl"
        source_meta = source_directory / f"agent-{agent_id}.meta.json"
        source_metadata, _ = validate_workflow_agent(
            source_directory, agent_id, session_id, parent_uuids
        )
        destination_jsonl = subagents_directory / source_jsonl.name
        destination_meta = subagents_directory / source_meta.name
        override_bytes = (
            expected_override_metadata(source_metadata, model_override)
            if model_override is not None
            else None
        )
        operations.append(
            {
                "agent_id": agent_id,
                "source_jsonl": source_jsonl,
                "source_meta": source_meta,
                "destination_jsonl": destination_jsonl,
                "destination_meta": destination_meta,
                "override_bytes": override_bytes,
            }
        )

    lock_path = subagents_directory / ".super-subagent.lock"
    linked: list[dict[str, Any]] = []
    with lock_path.open("a+b") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)

        # Check every destination before creating any links.
        for operation in operations:
            destination_jsonl = operation["destination_jsonl"]
            destination_meta = operation["destination_meta"]
            source_jsonl = operation["source_jsonl"]
            source_meta = operation["source_meta"]
            override_bytes = operation["override_bytes"]

            if (destination_jsonl.exists() or destination_jsonl.is_symlink()) and not same_symlink(
                destination_jsonl, source_jsonl
            ):
                raise UsageError(f"destination already differs: {destination_jsonl}")

            if destination_meta.exists() or destination_meta.is_symlink():
                metadata_matches = (
                    regular_file_has_bytes(destination_meta, override_bytes)
                    if override_bytes is not None
                    else same_symlink(destination_meta, source_meta)
                )
                if not metadata_matches:
                    raise UsageError(f"destination already differs: {destination_meta}")

        created_paths: list[Path] = []
        try:
            for operation in operations:
                destination_jsonl = operation["destination_jsonl"]
                destination_meta = operation["destination_meta"]
                source_jsonl = operation["source_jsonl"]
                source_meta = operation["source_meta"]
                override_bytes = operation["override_bytes"]

                if not (destination_meta.exists() or destination_meta.is_symlink()):
                    if override_bytes is None:
                        destination_meta.symlink_to(
                            os.path.relpath(source_meta, destination_meta.parent)
                        )
                    else:
                        write_bytes_exclusive(destination_meta, override_bytes)
                    created_paths.append(destination_meta)
                if not (destination_jsonl.exists() or destination_jsonl.is_symlink()):
                    destination_jsonl.symlink_to(
                        os.path.relpath(source_jsonl, destination_jsonl.parent)
                    )
                    created_paths.append(destination_jsonl)

                linked.append(
                    {
                        "agent_id": operation["agent_id"],
                        "jsonl": str(destination_jsonl),
                        "meta": str(destination_meta),
                        "model_override": model_override,
                        "send_message": {
                            "to": operation["agent_id"],
                            "message": "<continuation directive>",
                        },
                    }
                )
            fsync_directory(subagents_directory)
        except BaseException:
            for destination in reversed(created_paths):
                try:
                    destination.unlink()
                except FileNotFoundError:
                    pass
            fsync_directory(subagents_directory)
            raise

    return {
        "workflow": source_directory.name,
        "parent_session_id": session_id,
        "agents": linked,
    }


def add_parent_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--session-id",
        help="parent Claude Code session id; defaults to CLAUDE_CODE_SESSION_ID",
    )
    parser.add_argument(
        "--parent-jsonl",
        help="explicit parent session transcript; resolves ambiguous session ids",
    )
    parser.add_argument(
        "--projects-root",
        default=str(Path.home() / ".claude" / "projects"),
        help="Claude Code projects root, primarily for tests",
    )


def add_agent_creation_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("description", help="short description used to generate the agent name")
    parser.add_argument(
        "--model",
        default="inherit",
        help="explicit model id for --fresh; inherited context requires --fork-another-model to change models",
    )
    parser.add_argument(
        "--fork-another-model",
        action="store_true",
        help=(
            "acknowledge that another model cannot reuse the parent's cached prefix "
            "and may process and cache it again"
        ),
    )
    parser.add_argument("--name", help="override the generated agent name")
    parser.add_argument("--agent-id", help="use an explicit agent id instead of generating one")
    parser.add_argument(
        "--spawn-depth",
        type=int,
        default=None,
        help="metadata spawn depth; defaults to 1 from main or parent depth plus 1",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare fresh workers or forks, and resume workflow agents through SendMessage."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser(
        "prepare",
        help="prepare a fresh worker or a child inheriting the caller's context",
    )
    add_agent_creation_options(prepare)
    source = prepare.add_mutually_exclusive_group()
    source.add_argument(
        "--fresh",
        action="store_true",
        help="prepare a regular agent with an explicit model and without inherited conversation history",
    )
    source.add_argument(
        "--from-main",
        action="store_true",
        help="fork the main conversation instead of detecting the caller",
    )
    source.add_argument("--from-agent-id", help="exact source agent id")
    source.add_argument(
        "--from-agent-name",
        help="source metadata name; it must match exactly one agent",
    )
    prepare.add_argument(
        "--caller-discovery-timeout",
        type=float,
        default=DEFAULT_CALLER_DISCOVERY_TIMEOUT_SECONDS,
        help=(
            "seconds to wait for the caller's active prepare invocation; "
            f"default {DEFAULT_CALLER_DISCOVERY_TIMEOUT_SECONDS:g}, maximum "
            f"{MAX_CALLER_DISCOVERY_TIMEOUT_SECONDS:g}"
        ),
    )
    prepare.add_argument(
        "--parent-last-uuid",
        help="explicit main transcript UUID; valid only when preparing from main",
    )
    directive = prepare.add_mutually_exclusive_group()
    directive.add_argument(
        "--directive",
        help="the child's directive, which ends its copy as in Claude Code's own forks",
    )
    directive.add_argument(
        "--directive-file",
        help="read the child's directive from this file",
    )
    add_parent_options(prepare)
    prepare.set_defaults(handler=prepare_agent)

    link = subparsers.add_parser(
        "link-workflow",
        help="make workflow agent transcripts visible to SendMessage",
    )
    link.add_argument("workflow", help="wf_* run id or path to its agent directory")
    link.add_argument(
        "--agent-id",
        action="append",
        help="link only this agent id; repeat to select several",
    )
    link.add_argument(
        "--model",
        help="write a top-level metadata copy with this model instead of symlinking metadata",
    )
    add_parent_options(link)
    link.set_defaults(handler=link_workflow_agents)

    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    requested_depth = getattr(args, "spawn_depth", None)
    if requested_depth is not None and requested_depth < 0:
        parser.error("--spawn-depth must be non-negative")
    try:
        result = args.handler(args)
    except UsageError as error:
        print(f"super-subagent: {error}", file=sys.stderr)
        return 2
    if warning := result.get("cache_warning"):
        print(f"super-subagent: WARNING: {warning}", file=sys.stderr)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
