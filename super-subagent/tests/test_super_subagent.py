import argparse
import contextlib
import importlib.util
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).parents[1] / "scripts" / "super_subagent.py"
SPEC = importlib.util.spec_from_file_location("super_subagent", SCRIPT)
super_subagent = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(super_subagent)

TEST_CALLER_INVOCATION_ID = "0123456789abcdef0123456789abcdef"
TEST_STALE_INVOCATION_ID = "fedcba9876543210fedcba9876543210"
TEST_DIRECTIVE = "Run the fixture directive and report its result."


def invocation_command(command, invocation_id=TEST_CALLER_INVOCATION_ID):
    return f"{super_subagent.CALLER_INVOCATION_ENV}={invocation_id} {command}"


class SuperSubagentTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.projects = self.root / "projects"
        self.project = self.projects / "-tmp-project"
        self.project.mkdir(parents=True)
        self.session_id = "11111111-2222-4333-8444-555555555555"
        self.parent = self.project / f"{self.session_id}.jsonl"

    def tearDown(self):
        self.temporary.cleanup()

    def caller_environment(self, invocation_id=TEST_CALLER_INVOCATION_ID):
        return mock.patch.dict(os.environ, {super_subagent.CALLER_INVOCATION_ENV: invocation_id})

    def write_parent(self, entries):
        self.parent.write_text(
            "".join(json.dumps(entry) + "\n" for entry in entries),
            encoding="utf-8",
        )

    def prepare_args(self, **changes):
        values = {
            "description": "Review the proxy retirement tests",
            "model": "gpt-5.6-sol",
            "fresh": False,
            "fork_another_model": True,
            "name": None,
            "agent_id": "areview-proxy-retirement-tests-0123456789abcdef",
            "spawn_depth": None,
            "parent_last_uuid": None,
            "from_main": True,
            "from_agent_id": None,
            "from_agent_name": None,
            "caller_discovery_timeout": 1.0,
            "directive": TEST_DIRECTIVE,
            "directive_file": None,
            "session_id": self.session_id,
            "parent_jsonl": None,
            "projects_root": str(self.projects),
        }
        values.update(changes)
        return argparse.Namespace(**values)

    def fresh_args(self, **changes):
        return self.prepare_args(**{
            "fresh": True, "model": "gpt-6.1-sol", "fork_another_model": False,
            "from_main": False, "directive": None, **changes,
        })

    def test_fresh_preparation_does_not_read_or_inherit_history(self):
        original = b"not even a valid transcript; its contents must not be read\n"
        self.parent.write_bytes(original)
        with mock.patch.object(super_subagent, "discover_prepare_caller", side_effect=AssertionError), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError), \
                mock.patch.object(Path, "read_text", side_effect=AssertionError):
            result = super_subagent.prepare_agent(self.fresh_args())
        self.assertEqual(result["mode"], "fresh")
        self.assertEqual(result["model"], "gpt-6.1-sol")
        self.assertNotIn("cache_warning", result)
        self.assertNotIn("parent_last_uuid", result)
        records = super_subagent.read_transcript_records(Path(result["jsonl"]))
        self.assertEqual(len(records), 1)
        seed = records[0]
        self.assertEqual(seed["type"], "user")
        self.assertIsNone(seed["parentUuid"])
        self.assertTrue(seed["isSidechain"])
        self.assertEqual(seed["sessionId"], self.session_id)
        self.assertEqual(seed["agentId"], result["agent_id"])
        self.assertEqual(seed["cwd"], os.getcwd())
        self.assertIn("fresh worker", seed["message"]["content"][0]["text"])
        self.assertNotIn("fork", seed["message"]["content"][0]["text"])
        metadata = json.loads(Path(result["meta"]).read_text())
        self.assertEqual(metadata["agentType"], "general-purpose")
        self.assertEqual(metadata["model"], "gpt-6.1-sol")
        self.assertEqual(metadata["spawnDepth"], 1)
        self.assertNotIn("isFork", metadata)
        self.assertNotIn("parentAgentId", metadata)
        for filename in (result["jsonl"], result["meta"]):
            self.assertEqual(stat.S_IMODE(Path(filename).stat().st_mode), 0o600)
        self.assertEqual(self.parent.read_bytes(), original)
        self.assertEqual(result["send_message"]["to"], result["agent_id"])

    def test_fresh_creation_options_and_other_provider_model(self):
        self.parent.touch()
        result = super_subagent.prepare_agent(self.fresh_args(
            model="  provider/model-name  ", name="chosen-worker", spawn_depth=3,
            parent_jsonl=str(self.parent),
        ))
        metadata = json.loads(Path(result["meta"]).read_text())
        self.assertEqual(metadata["model"], "provider/model-name")
        self.assertEqual(metadata["name"], "chosen-worker")
        self.assertEqual(metadata["spawnDepth"], 3)

    def test_fresh_requires_explicit_model_and_rejects_history_options(self):
        self.parent.touch()
        cases = [
            {"model": "inherit"}, {"model": ""}, {"model": "   "},
            {"fork_another_model": True}, {"parent_last_uuid": "history-point"},
            {"from_main": True}, {"from_agent_id": "asource-0123456789abcdef"},
            {"from_agent_name": "source"},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(super_subagent.UsageError):
                    super_subagent.prepare_agent(self.fresh_args(**changes))
        self.assertFalse((self.project / self.session_id / "subagents").exists())

    def test_fresh_publication_does_not_overwrite_an_existing_agent(self):
        self.parent.touch()
        result = super_subagent.prepare_agent(self.fresh_args())
        before = {key: Path(result[key]).read_bytes() for key in ("jsonl", "meta")}
        with self.assertRaisesRegex(super_subagent.UsageError, "already exists"):
            super_subagent.prepare_agent(self.fresh_args())
        self.assertEqual({key: Path(result[key]).read_bytes() for key in before}, before)

    def test_fresh_cli_uses_session_environment_without_invocation_nonce(self):
        self.parent.touch()
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": self.session_id}, clear=True), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = super_subagent.main([
                "prepare", "Fresh review", "--fresh", "--model", "gpt-6.1-sol",
                "--projects-root", str(self.projects),
            ])
        self.assertEqual(code, 0)
        self.assertEqual(errors.getvalue(), "")
        result = json.loads(output.getvalue())
        self.assertEqual(result["mode"], "fresh")
        self.assertEqual(result["parent_session_id"], self.session_id)
        self.assertTrue(Path(result["meta"]).is_file())

    def test_fresh_cli_rejects_fork_source_and_missing_model(self):
        self.parent.touch()
        parser = super_subagent.build_parser()
        for option in (["--from-main"], ["--from-agent-id", "asource-0123456789abcdef"],
                       ["--from-agent-name", "source"]):
            with self.subTest(option=option), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args(["prepare", "Fresh", "--fresh", *option])
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = super_subagent.main([
                "prepare", "Fresh", "--fresh", "--parent-jsonl", str(self.parent),
            ])
        self.assertEqual(code, 2)
        self.assertIn("requires an explicit --model", errors.getvalue())

    def link_args(self, workflow, **changes):
        values = {
            "workflow": workflow,
            "agent_id": None,
            "model": None,
            "session_id": self.session_id,
            "parent_jsonl": None,
            "projects_root": str(self.projects),
        }
        values.update(changes)
        return argparse.Namespace(**values)

    def worker_prepare_args(self, **changes):
        values = vars(
            self.prepare_args(
                description="Continue the source fork",
                model="inherit",
                fork_another_model=False,
                agent_id="atarget-worker-child-0123456789abcdef",
                from_main=False,
                from_agent_id="asource-fork-0123456789abcdef",
            )
        )
        values.update(changes)
        return argparse.Namespace(**values)

    def write_source_agent(
        self,
        agent_id,
        records,
        name="source-fork",
        metadata=None,
        directory=None,
    ):
        subagents = directory or self.project / self.session_id / "subagents"
        subagents.mkdir(parents=True, exist_ok=True)
        transcript = subagents / f"agent-{agent_id}.jsonl"
        transcript.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )
        # What Claude Code 2.1.323 writes for a built-in fork.
        stored_metadata = metadata or {
            "agentType": "fork",
            "isFork": True,
            "isBuiltIn": True,
            "name": name,
            "spawnDepth": 1,
            "requestShape": "background",
            "requestNonInteractive": False,
            "model": "inherit",
        }
        (subagents / f"agent-{agent_id}.meta.json").write_text(
            json.dumps(stored_metadata) + "\n",
            encoding="utf-8",
        )
        return transcript

    def padding_history(self):
        return [
            {"type": "user", "uuid": "before", "parentUuid": None,
             "promptId": "keep-this-prompt", "message": {"role": "user", "content": "keep \u0000 and \t"}},
            {"type": "assistant", "uuid": "after", "parentUuid": "before",
             "message": {"id": "kept-response", "role": "assistant", "stop_reason": "end_turn",
                         "content": [{"type": "text", "text": "after padding"}]}},
        ]

    def main_prepare_record(self, command):
        return {
            "type": "assistant", "uuid": "prepare-call", "parentUuid": "before",
            "isSidechain": False, "timestamp": time.time(),
            "message": {"id": "prepare-response", "role": "assistant", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": "call_prepare", "name": "Bash",
                                     "input": {"command": command}}]},
        }

    def test_shared_reader_ignores_only_padding_rows(self):
        records = self.padding_history()
        for padding in (b"\x00" * 1683 + b"\n", b"\n", b" \t\r\n", b"\x00 \t\x00\r\n"):
            with self.subTest(padding_bytes=len(padding)):
                raw = super_subagent.json_line(records[0]) + padding + super_subagent.json_line(records[1])
                self.parent.write_bytes(raw)
                self.assertEqual(super_subagent.read_transcript_records(self.parent), records)
                self.assertEqual(super_subagent.read_parent_reference(self.parent, None), ("after", records[1]))
                self.assertEqual(self.parent.read_bytes(), raw)

    def test_prepare_main_ignores_nul_padding(self):
        records = self.padding_history()
        raw = super_subagent.json_line(records[0]) + b"\x00" * 1683 + b"\n" + super_subagent.json_line(records[1])
        self.parent.write_bytes(raw)
        result = super_subagent.prepare_agent(self.prepare_args())
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], "after")
        self.assertNotIn("contextLength", reference)
        self.assertEqual(self.parent.read_bytes(), raw)

    def test_detects_both_nonce_segments_after_padding_with_python_flags(self):
        descriptions = ["First padded child", "Second padded child"]
        nonces = [TEST_CALLER_INVOCATION_ID, TEST_STALE_INVOCATION_ID]
        command = " && ".join(
            invocation_command(f"python3 -I -B {SCRIPT} prepare '{description}'", nonce)
            for description, nonce in zip(descriptions, nonces)
        )
        raw = (super_subagent.json_line(self.padding_history()[0]) + b"\x00" * 1683 + b"\n"
               + super_subagent.json_line(self.main_prepare_record(command)))
        self.parent.write_bytes(raw)
        for number, (description, nonce) in enumerate(zip(descriptions, nonces)):
            with self.subTest(segment=number):
                with self.caller_environment(nonce):
                    result = super_subagent.prepare_agent(self.prepare_args(
                        description=description, from_main=False, model="inherit", fork_another_model=False,
                        agent_id=f"apadded-main-{number:016x}",
                    ))
                reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
                self.assertEqual(reference["parentLastUuid"], "before")
                self.assertNotIn("contextLength", reference)
        self.assertEqual(self.parent.read_bytes(), raw)

    def test_worker_copy_preserves_valid_history_around_padding(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        source = self.write_source_agent(source_id, records)
        lines = [super_subagent.json_line(record) for record in records]
        raw = b"".join(lines[:2]) + b"\x00" * 1683 + b"\n \t\r\n" + b"".join(lines[2:])
        source.write_bytes(raw)
        with self.caller_environment():
            result = super_subagent.prepare_agent(self.worker_prepare_args(from_agent_id=None))
        copied = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])
        self.assertEqual(source.read_bytes(), raw)

    def test_shared_reader_reports_actual_malformed_json_at_its_physical_row(self):
        records = self.padding_history()
        for malformed in (b'{"broken":}\n', b'not-json\n', b'\x00{"type":"user"}\n', b'{"content":"a\x00b"}\n'):
            with self.subTest(malformed=repr(malformed)):
                raw = (super_subagent.json_line(records[0]) + b"\n" + b"\x00" * 1683 + b"\n"
                       + malformed + super_subagent.json_line(records[1]))
                self.parent.write_bytes(raw)
                for reader in (lambda: super_subagent.read_transcript_records(self.parent),):
                    with self.assertRaises(super_subagent.UsageError) as raised:
                        reader()
                    self.assertIn(str(self.parent), str(raised.exception))
                    self.assertIn("at line 4:", str(raised.exception))
                    self.assertIn("invalid JSON", str(raised.exception))
                self.assertEqual(self.parent.read_bytes(), raw)

    def test_shared_reader_retains_incomplete_final_write_handling(self):
        records = self.padding_history()
        prefix = super_subagent.json_line(records[0]) + b"\x00" * 1683 + b"\n" + super_subagent.json_line(records[1])
        self.parent.write_bytes(prefix + b'{"type":')
        self.assertEqual(super_subagent.read_transcript_records(self.parent), records)
        self.assertEqual(super_subagent.read_parent_reference(self.parent, None), ("after", records[1]))
        self.parent.write_bytes(prefix + b'{"type":\n')
        for reader in (lambda: super_subagent.read_transcript_records(self.parent),):
            with self.assertRaisesRegex(super_subagent.UsageError, "at line 4:"):
                reader()
        self.parent.write_bytes(prefix.rstrip(b"\n"))
        self.assertEqual(super_subagent.read_transcript_records(self.parent), records)

    def test_main_nonce_lookup_ignores_unrelated_malformed_history(self):
        description = "Unreadable parent"
        command = invocation_command(f"python3 -I -B {SCRIPT} prepare '{description}'")
        old_record = self.padding_history()[0]
        old_record["message"]["content"] = "unrelated-history-must-not-be-decoded"
        raw = (super_subagent.json_line(old_record) + b'{"broken":}\n'
               + super_subagent.json_line(self.main_prepare_record(command)))
        self.parent.write_bytes(raw)
        loads = json.loads

        def decode_lookup_only(value, *args, **kwargs):
            self.assertNotIn("unrelated-history-must-not-be-decoded", value)
            return loads(value, *args, **kwargs)

        with self.caller_environment():
            with mock.patch.object(super_subagent, "read_transcript_records", side_effect=AssertionError("full parse")):
                with mock.patch.object(super_subagent.json, "loads", side_effect=decode_lookup_only):
                    result = super_subagent.prepare_agent(self.prepare_args(
                        description=description, from_main=False,
                    ))
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], "before")
        self.assertEqual(self.parent.read_bytes(), raw)

    def test_automatic_discovery_reports_io_failure_with_the_path(self):
        self.write_parent(self.padding_history())
        error = PermissionError(13, "Permission denied", str(self.parent))
        with self.caller_environment():
            # Discovery reads transcripts through TranscriptTail; a failure there must be reported.
            with mock.patch.object(super_subagent.TranscriptTail, "read", side_effect=error):
                with self.assertRaises(super_subagent.UsageError) as raised:
                    super_subagent.prepare_agent(self.prepare_args(
                        from_main=False, caller_discovery_timeout=0.02,
                    ))
        diagnostic = str(raised.exception)
        self.assertIn("transcript read failures", diagnostic)
        self.assertIn(str(self.parent), diagnostic)
        self.assertIn("Permission denied", diagnostic)

    def test_unreadable_other_worker_does_not_hide_a_valid_caller(self):
        description = "Readable main"
        command = invocation_command(f"python3 -I -B {SCRIPT} prepare '{description}'")
        self.write_parent([self.padding_history()[0], self.main_prepare_record(command)])
        other = self.write_source_agent("aunreadable-worker-0123456789abcdef", [])
        other.write_bytes(b'{"broken":}\n')
        with self.caller_environment():
            result = super_subagent.prepare_agent(self.prepare_args(description=description, from_main=False))
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], "before")

    def test_explicit_main_uuid_ignores_unrelated_malformed_history(self):
        before, after = self.padding_history()
        mention = {"type": "user", "uuid": "quoted-uuid", "parentUuid": "after",
                   "message": {"role": "user", "content": "The UUID is after"}}
        raw = (b'{"broken":}\n' + super_subagent.json_line(before) + super_subagent.json_line(after)
               + super_subagent.json_line(mention) + b'{"irrelevant":}\n')
        self.parent.write_bytes(raw)
        with mock.patch.object(super_subagent, "read_transcript_records", side_effect=AssertionError("full parse")):
            result = super_subagent.prepare_agent(self.prepare_args(parent_last_uuid="after"))
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], "after")
        self.assertEqual(self.parent.read_bytes(), raw)

    def test_nonce_mentions_do_not_identify_a_tool_invocation(self):
        description = "Real call only"
        command = invocation_command(f"python3 -I -B {SCRIPT} prepare '{description}'")
        actual = self.main_prepare_record(command)
        mentions = [
            {"type": "user", "uuid": "user-mention", "message": {"role": "user", "content": command}},
            {"type": "assistant", "uuid": "text-mention", "timestamp": time.time(),
             "message": {"id": "quoted-response", "role": "assistant", "content": [{"type": "text", "text": command}]}},
            {"type": "user", "uuid": "result-mention", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "unrelated", "content": command}]}},
            {"type": "api-request-blob", "blob": actual},
            {"type": "assistant", "uuid": "invalid-assistant", "message": None,
             "quoted": command + " prepare-response call_prepare"},
            {"type": "user", "uuid": "invalid-user", "message": None,
             "quoted": command + " prepare-response call_prepare"},
        ]
        for number, fake_command in enumerate((
            f"printf '%s' '{command}'",
            f"true # ignored ; {command}",
            f"printf '%s' '&&' '{super_subagent.CALLER_INVOCATION_ENV}={TEST_CALLER_INVOCATION_ID}' python3 {SCRIPT} prepare '{description}'",
        )):
            record = self.main_prepare_record(fake_command)
            record["uuid"] = f"fake-{number}"
            record["message"]["id"] = f"fake-response-{number}"
            mentions.append(record)
        self.write_parent([self.padding_history()[0], *mentions])
        found = super_subagent.active_prepare_invocations(self.parent, None, description, TEST_CALLER_INVOCATION_ID)
        self.assertEqual(found, [])
        self.write_parent([self.padding_history()[0], *mentions, actual])
        found = super_subagent.active_prepare_invocations(self.parent, None, description, TEST_CALLER_INVOCATION_ID)
        self.assertEqual([entry.assistant_uuid for entry in found], [actual["uuid"]])

    def test_command_matching_preserves_quoted_operators_and_comments(self):
        description = "A child"
        assignment = f"{super_subagent.CALLER_INVOCATION_ENV}={TEST_CALLER_INVOCATION_ID}"
        executable = f"python3 -I -B {SCRIPT} prepare '{description}'"
        valid = (
            f"{assignment} {executable}",
            f"# comment\n{assignment} {executable}",
            assignment + " " + chr(92) + "\n " + executable,
            f"X='two words' {assignment} {executable}",
            f"env '{assignment}' {executable}",
            f"{assignment} {executable} > /tmp/output 2>&1",
        )
        invalid = (
            f"echo ignored # {assignment} {executable}",
            f"echo ignored # ; {assignment} {executable}",
            f"printf '%s' '&&' '{assignment}' {executable}",
            f"'{assignment}' {executable}",
            f"printf x >& {assignment} {executable}",
            f"printf x &> {assignment} {executable}",
            f"printf x >| {assignment} {executable}",
            f"cat <<'END'\n{assignment} {executable}\nEND",
        )
        for command in valid:
            with self.subTest(valid=command):
                self.assertTrue(super_subagent.command_invokes_prepare(command, description, TEST_CALLER_INVOCATION_ID))
        for command in invalid:
            with self.subTest(invalid=command):
                self.assertFalse(super_subagent.command_invokes_prepare(command, description, TEST_CALLER_INVOCATION_ID))

    def test_command_matching_skips_heredoc_bodies_and_compound_segments(self):
        description = "A child"
        assignment = f"{super_subagent.CALLER_INVOCATION_ENV}={TEST_CALLER_INVOCATION_ID}"
        executable = f"python3 -I -B {SCRIPT} prepare '{description}'"
        helper = f"{assignment} {executable}"
        valid = (
            # The call that found no caller: a here-document that writes the directive, then the helper.
            f"cat > /tmp/directive <<'EOF'\nbody with $(x), (y), `z` and ; {helper}\nEOF\n{helper} 2>&1 | tail -20",
            f"cat <<A <<\"B\"\nfirst\nA\nsecond\nB\n{helper}",
            f"cat <<-END\n\tbody\n\tEND\n{helper}",
            f"cat <<\\END\nbody\nEND\n{helper}",
            f"cat <<< word; {helper}",
            f"X=$(date) && {helper}",
            f"echo \"$(date)\"; {helper}",
            f"(cd /tmp; ls) && {helper}",
            f"echo `date`; {helper}",
            f"{helper} --directive 'literal $(x)'",
        )
        invalid = (
            f"cat <<'END'\n{helper}\nEND",
            f"cat <<END\n{helper}",
            f"{helper} --directive \"$(cat /tmp/directive)\"",
            f"{helper} --directive `cat /tmp/directive`",
            f"echo $({helper})",
            f"({helper})",
            f"f() {{ {helper}; }}; f",
            f"echo ) ; {helper}",
            f"echo $(unclosed ; {helper}",
        )
        for command in valid:
            with self.subTest(valid=command):
                self.assertTrue(super_subagent.command_invokes_prepare(command, description, TEST_CALLER_INVOCATION_ID))
        for command in invalid:
            with self.subTest(invalid=command):
                self.assertFalse(super_subagent.command_invokes_prepare(command, description, TEST_CALLER_INVOCATION_ID))

    def test_matching_malformed_nonce_record_reports_its_row(self):
        raw = (super_subagent.json_line(self.padding_history()[0])
               + b'{"type":"assistant","nonce":"' + TEST_CALLER_INVOCATION_ID.encode() + b'",broken}\n')
        self.parent.write_bytes(raw)
        with self.caller_environment():
            with self.assertRaises(super_subagent.UsageError) as raised:
                super_subagent.prepare_agent(self.prepare_args(from_main=False, caller_discovery_timeout=0.02))
        self.assertIn(str(self.parent), str(raised.exception))
        self.assertIn("at line 2:", str(raised.exception))

    def test_matching_malformed_uuid_record_reports_its_row(self):
        self.parent.write_bytes(b'{"uuid":"requested",broken}\n')
        with self.assertRaisesRegex(super_subagent.UsageError, "at line 1:"):
            super_subagent.prepare_agent(self.prepare_args(parent_last_uuid="requested"))
        with self.assertRaisesRegex(super_subagent.UsageError, "empty lookup identifier"):
            super_subagent.prepare_agent(self.prepare_args(parent_last_uuid=""))

    def test_completed_tool_call_is_not_an_active_nonce_match(self):
        description = "Completed call"
        command = invocation_command(f"python3 {SCRIPT} prepare '{description}'")
        call = self.main_prepare_record(command)
        result = {"type": "user", "uuid": "done", "parentUuid": call["uuid"], "message": {
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_prepare", "content": "done"}]}}
        self.write_parent([self.padding_history()[0], call, result])
        self.assertEqual(super_subagent.active_prepare_invocations(self.parent, None, description, TEST_CALLER_INVOCATION_ID), [])

    def test_nonce_lookup_retains_uniqueness_and_freshness(self):
        description = "Unique fresh call"
        command = invocation_command(f"python3 {SCRIPT} prepare '{description}'")
        first = self.main_prepare_record(command)
        second = json.loads(json.dumps(first))
        second["uuid"] = "another-call"
        second["message"]["content"][0]["id"] = "another-tool"
        self.write_parent([self.padding_history()[0], first, second])
        with self.caller_environment():
            with self.assertRaisesRegex(super_subagent.UsageError, "could not identify one caller"):
                super_subagent.prepare_agent(self.prepare_args(description=description, from_main=False, caller_discovery_timeout=0.02))
        for timestamp in (time.time() - 60, None, float("nan")):
            with self.subTest(timestamp=timestamp):
                first["timestamp"] = timestamp
                self.write_parent([self.padding_history()[0], first])
                with self.caller_environment():
                    with self.assertRaisesRegex(super_subagent.UsageError, "candidates: none"):
                        super_subagent.prepare_agent(self.prepare_args(description=description, from_main=False, caller_discovery_timeout=0.02))

    def test_worker_environment_requires_a_verified_fresh_invocation(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        for number, kind in enumerate(("expired", "mention")):
            with self.subTest(kind=kind):
                records = self.source_fork_records(source_id)
                if kind == "expired":
                    records[-1]["timestamp"] = time.time() - 60
                else:
                    command = records[-1]["message"]["content"][0]["input"]["command"]
                    records[-1]["message"]["content"] = [{"type": "text", "text": command}]
                self.write_source_agent(source_id, records)
                with self.caller_environment():
                    with self.assertRaisesRegex(super_subagent.UsageError, "could not identify one caller"):
                        super_subagent.prepare_agent(self.worker_prepare_args(
                            from_agent_id=None, agent_id=f"aworker-nonce-{number:016x}"
                        ))

    def test_description_slug_uses_readable_words(self):
        self.assertEqual(
            super_subagent.description_slug("Write a skill named /super-subagent, with a helper"),
            "write-skill-super-subagent-helper",
        )
        self.assertEqual(super_subagent.description_slug("!!!"), "agent")

    def test_agent_id_validation_matches_send_message_recipient_syntax(self):
        valid = (
            "a0123456789abcdef",
            "areview-worker-0123456789abcdef",
            f"a{'x' * 63}-0123456789abcdef",
        )
        invalid = (
            "a0123456789abcde",
            "areview-worker-0123456789abcde",
            "areview-worker-0123456789ABCDEf",
            f"a{'x' * 64}-0123456789abcdef",
            "areview.worker-0123456789abcdef",
        )
        for agent_id in valid:
            with self.subTest(agent_id=agent_id):
                self.assertEqual(super_subagent.validate_agent_id(agent_id), agent_id)
        for agent_id in invalid:
            with self.subTest(agent_id=agent_id):
                with self.assertRaises(super_subagent.UsageError):
                    super_subagent.validate_agent_id(agent_id)

    def test_prepare_writes_fork_reference_and_arbitrary_model(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [
                {
                    "type": "user",
                    "uuid": root_uuid,
                    "parentUuid": None,
                    "isSidechain": False,
                    "message": {"role": "user", "content": "task"},
                }
            ]
        )

        result = super_subagent.prepare_agent(self.prepare_args())
        transcript = Path(result["jsonl"])
        metadata_path = Path(result["meta"])
        records = [json.loads(line) for line in transcript.read_text().splitlines()]
        reference, seed = records
        metadata = json.loads(metadata_path.read_text())

        self.assertEqual(reference["type"], "fork-context-ref")
        self.assertEqual(reference["agentId"], result["agent_id"])
        self.assertEqual(reference["parentSessionId"], self.session_id)
        self.assertEqual(reference["parentLastUuid"], root_uuid)
        self.assertEqual(seed["agentId"], result["agent_id"])
        self.assertIs(seed["isSidechain"], True)
        self.assertEqual(seed["type"], "user")
        self.assertEqual(
            seed["message"]["content"][0]["text"],
            super_subagent.FORK_BOILERPLATE + "\n\nYour directive: " + TEST_DIRECTIVE,
        )
        self.assertEqual(result["send_message"], {"to": result["agent_id"], "message": super_subagent.START_MESSAGE})
        self.assertEqual(metadata["agentType"], "general-purpose")
        self.assertNotIn("isFork", metadata)
        self.assertEqual(metadata["name"], "review-proxy-retirement-tests")
        self.assertEqual(metadata["model"], "gpt-5.6-sol")
        self.assertEqual(result["mode"], "fork-another-model")
        self.assertIn("cannot reuse the parent's prompt cache", result["cache_warning"])
        self.assertEqual(stat.S_IMODE(transcript.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(metadata_path.stat().st_mode), 0o600)

    def test_prepare_detects_main_caller(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        active_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        self.write_parent(
            [
                {"type": "user", "uuid": root_uuid, "parentUuid": None},
                {
                    "type": "assistant",
                    "uuid": active_uuid,
                    "parentUuid": root_uuid,
                    "timestamp": time.time(),
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_prepare_main",
                                "name": "Bash",
                                "input": {
                                    "command": invocation_command(
                                        "python3 /home/juraj/claude-skills/"
                                        "super-subagent/scripts/super_subagent.py "
                                        "prepare 'Main child'"
                                    )
                                },
                            }
                        ],
                    },
                },
            ]
        )

        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.prepare_args(
                    description="Main child",
                    model="inherit",
                    fork_another_model=False,
                    from_main=False,
                )
            )
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])

        self.assertEqual(reference["parentLastUuid"], root_uuid)
        self.assertNotIn("source_agent_id", result)
        self.assertEqual(result["mode"], "fork")

    def test_automatic_caller_detection_requires_internal_invocation_id(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root", "parentUuid": None}]
        )
        with mock.patch.dict(os.environ):
            os.environ.pop(super_subagent.CALLER_INVOCATION_ENV, None)
            with self.assertRaisesRegex(
                super_subagent.UsageError, "requires the invocation id"
            ):
                super_subagent.prepare_agent(
                    self.prepare_args(
                        description="Main child",
                        model="inherit",
                        fork_another_model=False,
                        from_main=False,
                    )
                )

    def test_prepare_requires_acknowledgement_for_another_model(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [{"type": "user", "uuid": root_uuid, "parentUuid": None}]
        )

        with self.assertRaisesRegex(
            super_subagent.UsageError, "requires --fork-another-model"
        ):
            super_subagent.prepare_agent(
                self.prepare_args(fork_another_model=False)
            )

        subagents = self.project / self.session_id / "subagents"
        self.assertFalse(
            (subagents / "agent-areview-proxy-retirement-tests-0123456789abcdef.jsonl").exists()
        )

    def test_prepare_cli_warns_about_separate_model_cache(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [{"type": "user", "uuid": root_uuid, "parentUuid": None}]
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = super_subagent.main(
                [
                    "prepare",
                    "Review the cache behavior",
                    "--model",
                    "gpt-5.6-sol",
                    "--fork-another-model",
                    "--from-main",
                    "--agent-id",
                    "acache-warning-0123456789abcdef",
                    "--parent-jsonl",
                    str(self.parent),
                    "--directive",
                    "Review the cache behavior and report it.",
                ]
            )

        self.assertEqual(status, 0)
        self.assertIn("cannot reuse the parent's prompt cache", stderr.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())["mode"], "fork-another-model")

    def test_prepare_inherit_uses_builtin_fork_metadata(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [{"type": "user", "uuid": root_uuid, "parentUuid": None}]
        )

        result = super_subagent.prepare_agent(
            self.prepare_args(model="inherit", fork_another_model=False)
        )
        metadata = json.loads(Path(result["meta"]).read_text())

        self.assertEqual(metadata["agentType"], "fork")
        self.assertIs(metadata["isFork"], True)
        self.assertEqual(metadata["model"], "inherit")
        self.assertEqual(metadata["spawnDepth"], 1)
        self.assertEqual(result["mode"], "fork")
        self.assertNotIn("cache_warning", result)

    def test_prepare_rejects_another_model_flag_with_inherit(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [{"type": "user", "uuid": root_uuid, "parentUuid": None}]
        )

        with self.assertRaisesRegex(
            super_subagent.UsageError, "requires a non-inherit"
        ):
            super_subagent.prepare_agent(
                self.prepare_args(model="inherit", fork_another_model=True)
            )

    def test_prepare_avoids_unmatched_parent_tool_use(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        tool_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        self.write_parent(
            [
                {
                    "type": "user",
                    "uuid": root_uuid,
                    "parentUuid": None,
                    "message": {"role": "user", "content": "task"},
                },
                {
                    "type": "assistant",
                    "uuid": tool_uuid,
                    "parentUuid": root_uuid,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": "call_active", "name": "Bash", "input": {}}
                        ],
                    },
                },
            ]
        )

        result = super_subagent.prepare_agent(self.prepare_args())
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], root_uuid)

    def test_prepare_rejects_explicit_unfinished_parent_tool_use(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        tool_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        self.write_parent(
            [
                {
                    "type": "user",
                    "uuid": root_uuid,
                    "parentUuid": None,
                    "message": {"role": "user", "content": "task"},
                },
                {
                    "type": "assistant",
                    "uuid": tool_uuid,
                    "parentUuid": root_uuid,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_explicit_active",
                                "name": "Bash",
                                "input": {},
                            }
                        ],
                    },
                },
                {
                    "type": "user",
                    "uuid": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                    "parentUuid": tool_uuid,
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "call_explicit_active",
                                "content": "later result",
                            }
                        ],
                    },
                },
            ]
        )

        with self.assertRaisesRegex(
            super_subagent.UsageError, "ends at an unfinished tool call"
        ):
            super_subagent.prepare_agent(
                self.prepare_args(parent_last_uuid=tool_uuid)
            )

    def test_prepare_refuses_to_replace_existing_agent_file(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.write_parent(
            [{"type": "user", "uuid": root_uuid, "parentUuid": None}]
        )
        subagents = self.project / self.session_id / "subagents"
        subagents.mkdir(parents=True)
        existing = subagents / "agent-areview-proxy-retirement-tests-0123456789abcdef.jsonl"
        existing.write_text("keep me\n")

        with self.assertRaisesRegex(super_subagent.UsageError, "already exists"):
            super_subagent.prepare_agent(self.prepare_args())
        self.assertEqual(existing.read_text(), "keep me\n")
        self.assertFalse(
            (subagents / "agent-areview-proxy-retirement-tests-0123456789abcdef.meta.json").exists()
        )

    def source_fork_records(self, source_id):
        return [
            {
                "type": "fork-context-ref",
                "agentId": source_id,
                "parentSessionId": self.session_id,
                "parentLastUuid": "parent-root-uuid",
                "contextLength": 12,
            },
            {
                "type": "user",
                "uuid": "source-user-1",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "sidechain-only-orchid-915"},
            },
            {
                "type": "assistant",
                "uuid": "source-assistant-tool-1",
                "parentUuid": "source-user-1",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": "2026-01-01T00:00:01Z",
                "message": {
                    "id": "response-completed-tools",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_completed_1",
                            "name": "Read",
                            "input": {"file_path": "/tmp/example-1"},
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
            {
                "type": "assistant",
                "uuid": "source-assistant-tool-2",
                "parentUuid": "source-assistant-tool-1",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": "2026-01-01T00:00:02Z",
                "message": {
                    "id": "response-completed-tools",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_completed_2",
                            "name": "Read",
                            "input": {"file_path": "/tmp/example-2"},
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
            {
                "type": "user",
                "uuid": "source-tool-result-1",
                "parentUuid": "source-assistant-tool-1",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": "2026-01-01T00:00:03Z",
                "sourceToolAssistantUUID": "source-assistant-tool-1",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "call_completed_1",
                            "content": "result 1",
                        }
                    ],
                },
            },
            {
                "type": "user",
                "uuid": "source-tool-result-2",
                "parentUuid": "source-assistant-tool-2",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": "2026-01-01T00:00:04Z",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "call_completed_2",
                            "content": "result 2",
                        }
                    ],
                },
            },
            {
                "type": "assistant",
                "uuid": "source-active-thinking",
                "parentUuid": "source-tool-result-2",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "response-active",
                    "role": "assistant",
                    "content": [{"type": "thinking", "thinking": "active"}],
                    "stop_reason": None,
                },
            },
            {
                "type": "assistant",
                "uuid": "source-active-tool",
                "parentUuid": "source-active-thinking",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": time.time(),
                "message": {
                    "id": "response-active",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_active",
                            "name": "Bash",
                            "input": {
                                "command": invocation_command(
                                    "python3 super_subagent.py prepare "
                                    "'Continue the source fork'"
                                )
                            },
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
        ]

    def completed_parallel_worker_records(self, source_id):
        records = self.source_fork_records(source_id)
        prefix = records[:2]
        prefix.append({
            "type": "assistant", "uuid": "parallel-prefix",
            "parentUuid": "source-user-1", "isSidechain": True,
            "agentId": source_id, "apiBlockIndex": 0,
            "timestamp": "2026-01-01T00:00:00Z",
            "message": {
                "id": "completed-parallel", "role": "assistant",
                "content": [{"type": "thinking", "thinking": "fixture", "signature": "keep"}],
                "stop_reason": None,
            },
        })
        calls, results = {}, {}
        for number, parent in enumerate(
            ("parallel-prefix", "parallel-call-1", "parallel-result-1", "parallel-result-2"), 1
        ):
            calls[number] = {
                "type": "assistant", "uuid": f"parallel-call-{number}",
                "parentUuid": parent, "isSidechain": True, "agentId": source_id,
                "apiBlockIndex": number, "timestamp": float(number),
                "message": {
                    "id": "completed-parallel", "role": "assistant",
                    "content": [{"type": "tool_use", "id": f"call_{number}",
                                 "name": "Read", "input": {"file_path": f"/fixture/{number}"}}],
                    "stop_reason": "tool_use",
                },
            }
            results[number] = {
                "type": "user", "uuid": f"parallel-result-{number}",
                "parentUuid": f"parallel-call-{number}", "isSidechain": True,
                "agentId": source_id, "timestamp": float(number) + 0.5,
                "sourceToolAssistantUUID": f"parallel-call-{number}",
                "message": {"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": f"call_{number}",
                    "content": f"result {number}",
                }]},
            }
        prefix.extend((calls[1], calls[2], results[1], calls[3], results[2],
                       calls[4], results[3], results[4]))
        prefix.append({
            "type": "assistant", "uuid": "after-parallel", "parentUuid": "parallel-result-4",
            "isSidechain": True, "agentId": source_id, "apiBlockIndex": 0,
            "message": {"id": "another-response", "role": "assistant",
                        "content": [{"type": "text", "text": "after parallel calls"}],
                        "stop_reason": "end_turn"},
        })
        records[-2]["parentUuid"] = "after-parallel"
        return prefix + records[-2:]

    def assert_copied_history(self, source_records, copied_records, source_id, target_id):
        expected = json.loads(json.dumps(source_records))
        for record in expected:
            if record.get("agentId") == source_id:
                record["agentId"] = target_id
        self.assertEqual(copied_records[:len(expected)], expected)

    def prepare_history_fixture(self, records, **changes):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        source = self.write_source_agent(source_id, records)
        before = source.read_bytes()
        result = super_subagent.prepare_agent(self.worker_prepare_args(**changes))
        copied = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assertEqual(source.read_bytes(), before)
        return result, copied

    def test_prepare_worker_preserves_branched_completed_history(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        result, copied = self.prepare_history_fixture(records)
        expected = records[:-2]
        self.assertEqual(
            [record.get("message") for record in copied[:len(expected)]],
            [record.get("message") for record in expected],
        )
        self.assert_copied_history(expected, copied, source_id, result["agent_id"])
        if len(copied) > len(expected):
            self.assertEqual(copied[len(expected)]["parentUuid"], "after-parallel")

        second = super_subagent.prepare_agent(self.worker_prepare_args(
            from_agent_id=result["agent_id"], agent_id="athird-worker-0123456789abcdef"
        ))
        recopied = [json.loads(line) for line in Path(second["jsonl"]).read_text().splitlines()]
        self.assert_copied_history(copied, recopied, result["agent_id"], second["agent_id"])

    def test_prepare_worker_preserves_existing_noncanonical_history(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        by_uuid = {record.get("uuid"): record for record in records}
        records[2:-3] = [by_uuid[name] for name in (
            "parallel-prefix", "parallel-call-1", "parallel-call-2",
            "parallel-result-2", "parallel-call-4", "parallel-result-1",
            "parallel-call-3", "parallel-result-3", "parallel-result-4",
        )]
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])

    def test_prepare_worker_preserves_block_metadata_without_interpreting_it(self):
        source_id = "asource-fork-0123456789abcdef"
        for number, index in enumerate((None, True, -1, 1.5, "3", 2)):
            with self.subTest(index=index):
                records = self.completed_parallel_worker_records(source_id)
                record = next(record for record in records if record.get("uuid") == "parallel-call-3")
                record["apiBlockIndex"] = index
                result, copied = self.prepare_history_fixture(
                    records, agent_id=f"aindices-{number:016x}"
                )
                self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])

    def test_prepare_worker_preserves_nonmessage_records_and_identifiers(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        records[1]["promptId"] = "original-prompt-id"
        records[1]["message"]["content"] = f"The source is {source_id}"
        records.insert(2, {
            "type": "content-replacement", "agentId": source_id,
            "messageId": "source-user-1", "replacement": "fixture replacement",
        })
        records.insert(3, {"type": "atis-latch", "atis": "fixture"})
        records.insert(-2, {
            "type": "api-request-blob", "agentId": source_id,
            "hash": "fixture-hash", "blob": {"agentId": source_id},
        })
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])
        if len(copied) > len(records) - 2:
            self.assertEqual(copied[len(records) - 2]["parentUuid"], "after-parallel")

    def test_prepare_worker_preserves_repeated_records(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        records.insert(-2, json.loads(json.dumps(records[1])))
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])

    def test_prepare_worker_explicit_source_keeps_an_unfinished_nonhelper_exchange(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        # An explicit source without a matched prepare invocation is copied
        # through EOF. The helper does not repair its pending tool calls.
        current = records[-1]
        current["message"]["content"] = [
            {"type": "tool_use", "id": "terminal-one", "name": "Read", "input": {}},
            {"type": "tool_use", "id": "terminal-two", "name": "Read", "input": {}},
        ]
        records.append({
            "type": "user", "uuid": "terminal-result", "parentUuid": current["uuid"],
            "agentId": source_id, "isSidechain": True, "timestamp": time.time() + 1,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "terminal-one", "content": "one"}
            ]},
        })
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records, copied, source_id, result["agent_id"])
        self.assertEqual(result["answered_tool_use_ids"], [])
        self.assertEqual(result["dropped_active_records"], 0)

    def test_prepare_worker_copies_a_completed_file_with_older_unfinished_turns(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)
        records.append({
            "type": "user", "uuid": "new-user-turn", "parentUuid": records[-1]["uuid"],
            "isSidechain": True, "agentId": source_id,
            "timestamp": time.time() + 1,
            "message": {"role": "user", "content": "A later instruction"},
        })
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records, copied, source_id, result["agent_id"])
        self.assertEqual(result["dropped_active_records"], 0)
        self.assertEqual(copied[-1]["parentUuid"], "new-user-turn")

    def test_prepare_worker_explicit_source_preserves_every_record_through_eof(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)[:2]
        records.extend([
            {"type": "assistant", "uuid": "completed", "parentUuid": "source-user-1",
             "agentId": source_id, "isSidechain": True, "timestamp": "2026-01-01T00:00:03Z",
             "message": {"id": "completed", "role": "assistant", "stop_reason": "end_turn",
                         "content": [{"type": "text", "text": "completed"}]}},
            {"type": "assistant", "uuid": "older-branch", "parentUuid": "source-user-1",
             "agentId": source_id, "isSidechain": True, "timestamp": "2026-01-01T00:00:02Z",
             "message": {"id": "older-branch", "role": "assistant", "stop_reason": None,
                         "content": [{"type": "text", "text": "unfinished"}]}},
        ])
        result, copied = self.prepare_history_fixture(records)
        self.assert_copied_history(records, copied, source_id, result["agent_id"])
        if len(copied) > len(records):
            self.assertEqual(copied[len(records)]["parentUuid"], "older-branch")
        self.assertEqual(result["dropped_active_records"], 0)

    def test_prepare_worker_keeps_the_active_invocation_boundary_after_new_input(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)
        records.append({
            "type": "user", "uuid": "input-after-helper", "parentUuid": records[-1]["uuid"],
            "agentId": source_id, "isSidechain": True, "timestamp": time.time() + 1,
            "message": {"role": "user", "content": "Input arriving after the helper started"},
        })
        with self.caller_environment():
            result, copied = self.prepare_history_fixture(records, from_agent_id=None)
        self.assert_copied_history(records[:-1], copied, source_id, result["agent_id"])
        self.assertNotIn("input-after-helper", json.dumps(copied))
        self.assertEqual(result["dropped_active_records"], 1)

    def test_worker_copy_uses_the_history_already_resolved_by_discovery(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        records = self.completed_parallel_worker_records(source_id)
        source = self.write_source_agent(source_id, records)
        discover = super_subagent.discover_prepare_caller
        read = super_subagent.read_transcript_records
        resolved = False

        def read_before_discovery_only(*args):
            self.assertFalse(resolved, "the copier reread a resolved source")
            return read(*args)

        def discover_then_append(*args):
            nonlocal resolved
            selection = discover(*args)
            resolved = True
            with source.open("a") as handle:
                handle.write(json.dumps({
                    "type": "user", "uuid": "arrived-after-discovery",
                    "agentId": source_id, "isSidechain": True,
                    "parentUuid": records[-1]["uuid"],
                    "message": {"role": "user", "content": "later input"},
                }) + "\n")
            return selection

        with mock.patch.object(super_subagent, "read_transcript_records", side_effect=read_before_discovery_only):
            with mock.patch.object(super_subagent, "discover_prepare_caller", side_effect=discover_then_append):
                result = super_subagent.prepare_agent(self.worker_prepare_args())
        copied = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assert_copied_history(records[:-2], copied, source_id, result["agent_id"])
        self.assertNotIn("arrived-after-discovery", Path(result["jsonl"]).read_text())

    def test_prepare_from_worker_copies_history_and_preserves_source(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        written = self.source_fork_records(source_id)
        source = self.write_source_agent(source_id, written)
        source_bytes = source.read_bytes()

        result = super_subagent.prepare_agent(self.worker_prepare_args())
        target_records = [
            json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()
        ]
        target_sidechain = target_records[1:]
        metadata = json.loads(Path(result["meta"]).read_text())

        self.assertEqual(source.read_bytes(), source_bytes)
        self.assertEqual(target_records[0]["type"], "fork-context-ref")
        self.assertEqual(target_records[0]["agentId"], result["agent_id"])
        # The whole source through the helper call, its result and the bootstrap.
        self.assertEqual(len(target_sidechain), 9)
        self.assertEqual(result["copied_sidechain_records"], 7)
        self.assertEqual(result["snapshot_boundary_records"], 2)
        self.assertEqual(result["dropped_active_records"], 0)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])
        self.assertEqual(target_sidechain[0]["parentUuid"], None)
        prior_uuids = {target_sidechain[0]["uuid"]}
        for current in target_sidechain[1:]:
            self.assertIn(current["parentUuid"], prior_uuids)
            prior_uuids.add(current["uuid"])
        result_record, bootstrap = target_sidechain[-2:]
        self.assertEqual(result_record["type"], "user")
        self.assertEqual(result_record["parentUuid"], "source-active-tool")
        self.assertEqual(result_record["sourceToolAssistantUUID"], "source-active-tool")
        self.assertEqual(result_record["agentId"], result["agent_id"])
        self.assertIs(result_record["isSidechain"], True)
        self.assertEqual(result_record["message"], {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": "call_active",
            "content": [{"type": "text", "text": super_subagent.FORK_STARTED_RESULT}],
        }]})
        self.assertEqual(bootstrap["type"], "user")
        self.assertEqual(bootstrap["parentUuid"], result_record["uuid"])
        self.assertEqual(bootstrap["message"]["role"], "user")
        self.assertEqual(
            bootstrap["message"]["content"][0]["text"],
            super_subagent.fork_message(TEST_DIRECTIVE),
        )
        source_uuids = {
            record["uuid"]
            for record in self.source_fork_records(source_id)
            if "uuid" in record
        }
        target_uuids = {record["uuid"] for record in target_sidechain}
        copied_history = target_records[:1 + result["copied_sidechain_records"]]
        self.assert_copied_history(written, copied_history, source_id, result["agent_id"])
        self.assertNotIn(result_record["uuid"], source_uuids)
        self.assertNotIn(bootstrap["uuid"], source_uuids)
        copied_tool_references = [
            record["sourceToolAssistantUUID"]
            for record in target_sidechain
            if isinstance(record.get("sourceToolAssistantUUID"), str)
        ]
        self.assertTrue(set(copied_tool_references) <= target_uuids)
        self.assertEqual(copied_tool_references, ["source-assistant-tool-1", "source-active-tool"])
        rendered = Path(result["jsonl"]).read_text()
        self.assertIn("sidechain-only-orchid-915", rendered)
        self.assertEqual(metadata["parentAgentId"], source_id)
        self.assertEqual(metadata["agentType"], "fork")
        self.assertIs(metadata["isFork"], True)
        self.assertEqual(metadata["spawnDepth"], 2)

    def test_prepare_from_worker_keeps_the_completed_response_before_the_helper_response(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)
        completed_tail = {
            "type": "assistant",
            "uuid": "source-completed-tail",
            "parentUuid": "source-tool-result-2",
            "isSidechain": True,
            "agentId": source_id,
            "timestamp": "2026-01-01T00:00:05Z",
            "message": {
                "id": "response-completed-tail",
                "role": "assistant",
                "content": [{"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
            },
        }
        active_index = next(
            index
            for index, record in enumerate(records)
            if record.get("uuid") == "source-active-thinking"
        )
        records[active_index]["parentUuid"] = "source-completed-tail"
        records.insert(active_index, completed_tail)
        self.write_source_agent(source_id, records)

        result = super_subagent.prepare_agent(self.worker_prepare_args())
        target_records = [
            json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()
        ]
        target_sidechain = target_records[1:]

        self.assertEqual(result["copied_sidechain_records"], 8)
        self.assertEqual(result["snapshot_boundary_records"], 2)
        self.assertEqual(
            [record.get("uuid") for record in target_sidechain[-5:-2]],
            ["source-completed-tail", "source-active-thinking", "source-active-tool"],
        )
        self.assertEqual(target_sidechain[-2]["message"]["content"][0]["tool_use_id"], "call_active")
        self.assertEqual(target_sidechain[-1]["type"], "user")
        self.assertEqual(target_sidechain[-1]["message"]["role"], "user")
        self.assertEqual(
            target_sidechain[-1]["message"]["content"][0]["text"],
            super_subagent.fork_message(TEST_DIRECTIVE),
        )

    def active_response_records(self, source_id, calls, results, helper_parent):
        """The source fork with an active response that made `calls` before the helper call:
        (uuid, call id, parent uuid) each, and `results` as (uuid, call id, parent uuid)."""
        records = [r for r in self.source_fork_records(source_id)
                   if r.get("uuid") not in ("source-active-thinking", "source-active-tool")]
        helper = next(r for r in self.source_fork_records(source_id) if r.get("uuid") == "source-active-tool")
        entries = []
        for uuid_, call_id, parent in calls:
            entries.append((uuid_, {
                "type": "assistant", "uuid": uuid_, "parentUuid": parent, "isSidechain": True,
                "agentId": source_id,
                "message": {"id": "response-active", "role": "assistant", "stop_reason": "tool_use",
                            "content": [{"type": "tool_use", "id": call_id, "name": "Read",
                                         "input": {"file_path": "/fixture/" + call_id}}]},
            }))
        for uuid_, call_id, parent in results:
            entries.append((uuid_, {
                "type": "user", "uuid": uuid_, "parentUuid": parent, "isSidechain": True,
                "agentId": source_id, "sourceToolAssistantUUID": parent,
                "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": call_id, "content": "read " + call_id}]},
            }))
        order = [u for u, _, _ in calls] + [u for u, _, _ in results]
        by_uuid = dict(entries)
        return records, by_uuid, order, {**helper, "parentUuid": helper_parent}

    def prepare_from(self, source_id, records):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        self.write_source_agent(source_id, records)
        result = super_subagent.prepare_agent(self.worker_prepare_args())
        target = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        return result, target[1:]

    def result_texts(self, sidechain):
        return {
            block["tool_use_id"]: block["content"][0]["text"]
            for record in sidechain if record.get("type") == "user"
            and isinstance(record["message"]["content"], list)
            for block in record["message"]["content"]
            if block.get("type") == "tool_result" and isinstance(block.get("content"), list)
        }

    def assert_one_new_leaf(self, sidechain, new_count):
        """Claude Code resumes from the newest record that is not another record's parent, so
        the records the helper adds chain one after another and end with the bootstrap."""
        new = sidechain[-new_count:]
        parents = {record.get("parentUuid") for record in sidechain}
        self.assertEqual([record["uuid"] for record in new if record["uuid"] not in parents],
                         [new[-1]["uuid"]])
        for before, after in zip(new, new[1:]):
            self.assertEqual(after["parentUuid"], before["uuid"])
        self.assertTrue(new[-1]["message"]["content"][0]["text"].endswith(
            super_subagent.fork_message(TEST_DIRECTIVE)))

    def test_prepare_from_worker_keeps_the_helper_call_after_completed_calls(self):
        # The response ran a Read, wrote its result, then called the helper: the layout
        # Claude Code 2.1.323 writes for calls made one after another.
        source_id = "asource-fork-0123456789abcdef"
        records, by_uuid, _, helper = self.active_response_records(
            source_id, [("call-before", "call_before", "source-tool-result-2")],
            [("result-before", "call_before", "call-before")], "result-before")
        result, sidechain = self.prepare_from(
            source_id, records + [by_uuid["call-before"], by_uuid["result-before"], helper])

        self.assertEqual([r.get("uuid") for r in sidechain[-5:-2]],
                         ["call-before", "result-before", "source-active-tool"])
        self.assertEqual(sidechain[-2]["parentUuid"], "source-active-tool")
        self.assertEqual(self.result_texts(sidechain), {"call_active": super_subagent.FORK_STARTED_RESULT})
        self.assert_one_new_leaf(sidechain, 2)
        self.assertEqual(result["dropped_active_records"], 0)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_prepare_from_worker_answers_an_earlier_call_whose_result_is_not_written(self):
        source_id = "asource-fork-0123456789abcdef"
        records, by_uuid, _, helper = self.active_response_records(
            source_id, [("call-before", "call_before", "source-tool-result-2")], [], "call-before")
        result, sidechain = self.prepare_from(source_id, records + [by_uuid["call-before"], helper])

        self.assertEqual([r.get("uuid") for r in sidechain[-5:-3]], ["call-before", "source-active-tool"])
        self.assertEqual(self.result_texts(sidechain), {
            "call_before": super_subagent.PARENT_CALL_RESULT,
            "call_active": super_subagent.FORK_STARTED_RESULT,
        })
        self.assertEqual([r["sourceToolAssistantUUID"] for r in sidechain[-3:-1]],
                         ["call-before", "source-active-tool"])
        self.assert_one_new_leaf(sidechain, 3)
        self.assertEqual(result["answered_tool_use_ids"], ["call_before", "call_active"])

    def test_prepare_from_worker_keeps_parallel_calls_whose_results_link_to_their_calls(self):
        source_id = "asource-fork-0123456789abcdef"
        records, by_uuid, order, helper = self.active_response_records(
            source_id,
            [("call-1", "call_1", "source-tool-result-2"), ("call-2", "call_2", "call-1")],
            [("result-1", "call_1", "call-1"), ("result-2", "call_2", "call-2")], "result-2")
        response = [by_uuid[u] for u in ("call-1", "call-2", "result-1", "result-2")] + [helper]
        result, sidechain = self.prepare_from(source_id, records + response)

        self.assert_copied_history(records[1:] + response, sidechain, source_id, result["agent_id"])
        self.assertEqual(self.result_texts(sidechain), {"call_active": super_subagent.FORK_STARTED_RESULT})
        self.assert_one_new_leaf(sidechain, 2)
        self.assertEqual(result["dropped_active_records"], 0)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_prepare_from_worker_answers_later_calls_and_keeps_late_results(self):
        # A Read before the helper call finished after the helper's record was written, and the
        # response made another call after it. Records of the source's next turn are left out.
        source_id = "asource-fork-0123456789abcdef"
        records, by_uuid, _, helper = self.active_response_records(
            source_id, [("call-before", "call_before", "source-tool-result-2")],
            [("result-before", "call_before", "call-before")], "call-before")
        later_call = {
            "type": "assistant", "uuid": "call-after", "parentUuid": "source-active-tool",
            "isSidechain": True, "agentId": source_id,
            "message": {"id": "response-active", "role": "assistant", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": "call_after", "name": "Read",
                                     "input": {"file_path": "/fixture/after"}}]},
        }
        next_turn = {
            "type": "attachment", "uuid": "next-turn", "parentUuid": "call-after",
            "isSidechain": True, "agentId": source_id,
            "attachment": {"type": "queued_command", "prompt": "later input"},
        }
        result, sidechain = self.prepare_from(
            source_id, records + [by_uuid["call-before"], helper, by_uuid["result-before"],
                                  later_call, next_turn])

        self.assertEqual([r.get("uuid") for r in sidechain[-7:-3]],
                         ["call-before", "source-active-tool", "result-before", "call-after"])
        self.assertNotIn("next-turn", [r.get("uuid") for r in sidechain])
        self.assertEqual(self.result_texts(sidechain), {
            "call_active": super_subagent.FORK_STARTED_RESULT,
            "call_after": super_subagent.PARENT_CALL_RESULT,
        })
        self.assertEqual(sidechain[-3]["parentUuid"], "call-after")
        self.assert_one_new_leaf(sidechain, 3)
        self.assertEqual(result["dropped_active_records"], 1)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active", "call_after"])

    def test_prepare_from_worker_keeps_a_record_that_a_later_call_chains_to(self):
        source_id = "asource-fork-0123456789abcdef"
        records, _, _, helper = self.active_response_records(source_id, [], [], "source-tool-result-2")
        progress = {
            "type": "progress", "uuid": "helper-progress", "parentUuid": "source-active-tool",
            "isSidechain": True, "agentId": source_id, "data": {"type": "bash_progress"},
        }
        later_call = {
            "type": "assistant", "uuid": "call-after", "parentUuid": "helper-progress",
            "isSidechain": True, "agentId": source_id,
            "message": {"id": "response-active", "role": "assistant", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": "call_after", "name": "Read",
                                     "input": {"file_path": "/fixture/after"}}]},
        }
        result, sidechain = self.prepare_from(source_id, records + [helper, progress, later_call])

        self.assertEqual([r.get("uuid") for r in sidechain[-6:-3]],
                         ["source-active-tool", "helper-progress", "call-after"])
        self.assert_one_new_leaf(sidechain, 3)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active", "call_after"])

    IDENTITY = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
    SHAPE_TOOLS = [
        {"name": "Agent", "description": "Launch an agent", "eager_input_streaming": True,
         "input_schema": {"type": "object", "properties": {"prompt": {"type": "string"}}}},
        {"name": "Bash", "description": "Run a command", "eager_input_streaming": True,
         "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}}},
        {"name": "DeferredToolPlaceholder", "description": "Reserved placeholder",
         "input_schema": {"type": "object", "properties": {}}, "defer_loading": True},
        {"type": "advisor_20260301", "name": "advisor", "model": "claude-opus-5-5", "defer_loading": True},
    ]

    def snapshot_worker_records(self, source_id, snapshot=None, shape_tools=None, request_id="request-1",
                                invocation_id=TEST_CALLER_INVOCATION_ID):
        """A general-purpose worker as Claude Code 2.1.323 writes it when its first response runs
        a command and then calls the helper: the first prompt snapshot holds the system prompt
        only, and the request records hold the identity line and the tools that were sent."""
        snapshot = snapshot or {"type": "prompt_snapshot", "systemPrompt": ["The agent prompt."],
                                "reminderFold": False, "echoWireToolInputs": True,
                                "contextRendering": "announced"}
        common = {"isSidechain": True, "agentId": source_id, "sessionId": self.session_id,
                  "cwd": "/tmp/worker-cwd", "version": "2.1.323", "gitBranch": "HEAD",
                  "userType": "external", "entrypoint": "cli"}
        response = {"model": "claude-haiku-5-5", "id": "response-active", "role": "assistant",
                    "stop_reason": "tool_use"}
        return [
            {**common, "type": "user", "uuid": "brief", "parentUuid": None,
             "message": {"role": "user", "content": "Run echo, then the helper."}},
            {**common, "type": "attachment", "uuid": "first-snapshot", "parentUuid": "brief",
             "timestamp": "2026-11-14T00:00:00.000Z", "attachment": snapshot},
            {"type": "api-request-shape", "sessionId": self.session_id, "agentId": source_id,
             "shapeHash": "shape-1", "shape": {
                 "system": [{"type": "text", "text": self.IDENTITY},
                            {"type": "text", "text": "The agent prompt."}],
                 "tools": shape_tools if shape_tools is not None else self.SHAPE_TOOLS}},
            {"type": "api-request", "sessionId": self.session_id, "agentId": source_id,
             "id": "request-1", "shapeHash": "shape-1", "params": {"model": "claude-haiku-5-5"}},
            {**common, "type": "assistant", "uuid": "echo-call", "parentUuid": "first-snapshot",
             "requestRef": request_id, "message": {**response, "content": [
                 {"type": "tool_use", "id": "call_echo", "name": "Bash", "input": {"command": "echo hi"}}]}},
            {**common, "type": "user", "uuid": "echo-result", "parentUuid": "echo-call",
             "sourceToolAssistantUUID": "echo-call", "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "call_echo", "content": "hi"}]}},
            {**common, "type": "assistant", "uuid": "helper-call", "parentUuid": "echo-result",
             "timestamp": time.time(), "requestRef": request_id, "message": {**response, "content": [
                 {"type": "tool_use", "id": "call_active", "name": "Bash", "input": {
                     "command": invocation_command("python3 super_subagent.py prepare 'Continue the source fork'",
                                                   invocation_id)}}]}},
        ]

    def prepare_snapshot_child(self, records):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = records[0]["agentId"]
        self.write_source_agent(source_id, records, metadata={"agentType": "general-purpose", "spawnDepth": 1})
        with self.caller_environment():
            result = super_subagent.prepare_agent(self.worker_prepare_args(from_agent_id=None))
        return result, [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]

    def test_child_copy_gets_the_prompt_snapshot_the_worker_writes_after_the_helper_call(self):
        source_id = "asnapshot-worker-0123456789abcdef"
        result, copied = self.prepare_snapshot_child(self.snapshot_worker_records(source_id))
        call_result, snapshot, bootstrap = copied[-3:]
        self.assertEqual(call_result["message"]["content"][0]["tool_use_id"], "call_active")
        self.assertEqual(snapshot["attachment"], {
            "type": "prompt_snapshot", "systemPrompt": ["The agent prompt."], "reminderFold": False,
            "echoWireToolInputs": True, "contextRendering": "announced",
            "tools": [{"name": tool["name"], "description": tool["description"], "schema": tool}
                      for tool in self.SHAPE_TOOLS[:2]],
            "cliPrefix": self.IDENTITY,
        })
        self.assertEqual(
            {key: snapshot[key] for key in ("type", "isSidechain", "agentId", "parentUuid", "cwd",
                                             "version", "sessionId", "gitBranch", "entrypoint")},
            {"type": "attachment", "isSidechain": True, "agentId": result["agent_id"],
             "parentUuid": call_result["uuid"], "cwd": "/tmp/worker-cwd", "version": "2.1.323",
             "sessionId": self.session_id, "gitBranch": "HEAD", "entrypoint": "cli"},
        )
        self.assertNotIn(snapshot["uuid"], {record.get("uuid") for record in copied[:-3]})
        self.assertEqual(bootstrap["parentUuid"], snapshot["uuid"])
        self.assert_one_new_leaf(copied, 3)
        self.assertEqual(result["snapshot_boundary_records"], 3)
        # The first snapshot stays in the copy as the worker wrote it.
        self.assertEqual(copied[1]["attachment"], self.snapshot_worker_records(source_id)[1]["attachment"])

    def test_child_copy_extends_a_snapshot_with_tools_declared_since(self):
        source_id = "asnapshot-worker-0123456789abcdef"
        recorded = [{"name": "Agent", "description": "Recorded agent text", "schema": {"name": "Agent"}}]
        later = {"name": "SendMessage", "description": "Send a message",
                 "input_schema": {"type": "object", "properties": {}}}
        records = self.snapshot_worker_records(source_id, snapshot={
            "type": "prompt_snapshot", "systemPrompt": ["The agent prompt."], "tools": recorded,
            "cliPrefix": self.IDENTITY, "systemTurns": True,
        }, shape_tools=[*self.SHAPE_TOOLS, later])
        _, copied = self.prepare_snapshot_child(records)
        self.assertEqual(copied[-2]["attachment"], {
            "type": "prompt_snapshot", "systemPrompt": ["The agent prompt."], "systemTurns": True,
            "tools": [*recorded,
                      {"name": "Bash", "description": "Run a command", "schema": self.SHAPE_TOOLS[1]},
                      {"name": "SendMessage", "description": "Send a message", "schema": later}],
            "cliPrefix": self.IDENTITY,
        })

    def test_child_copy_adds_no_snapshot_when_the_copy_holds_it_or_the_records_are_missing(self):
        source_id = "asnapshot-worker-0123456789abcdef"
        complete = {"type": "prompt_snapshot", "systemPrompt": ["The agent prompt."],
                    "cliPrefix": self.IDENTITY,
                    "tools": [{"name": tool["name"], "description": tool["description"], "schema": tool}
                              for tool in self.SHAPE_TOOLS[:2]]}
        # Each case runs its own helper call, so each has its own invocation id.
        ids = [f"{number:032x}" for number in range(1, 4)]
        cases = {
            "complete snapshot": self.snapshot_worker_records(
                source_id, snapshot=complete, invocation_id=ids[0]),
            "unknown request": self.snapshot_worker_records(
                source_id, request_id="request-2", invocation_id=ids[1]),
            "no snapshot": [record for record in self.snapshot_worker_records(
                source_id, invocation_id=ids[2]) if record.get("uuid") != "first-snapshot"],
        }
        cases["no snapshot"][3]["parentUuid"] = "brief"
        for number, (label, records) in enumerate(cases.items()):
            with self.subTest(label):
                self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
                self.write_source_agent(source_id, records, metadata={"agentType": "general-purpose", "spawnDepth": 1})
                with self.caller_environment(invocation_id=ids[number]):
                    result = super_subagent.prepare_agent(self.worker_prepare_args(
                        from_agent_id=None, agent_id=f"achild-{number:016x}"))
                copied = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
                self.assertEqual(result["snapshot_boundary_records"], 2)
                self.assertEqual([record["type"] for record in copied[-2:]], ["user", "user"])
                self.assertEqual(
                    sum(record.get("type") == "attachment" for record in copied),
                    sum(record.get("type") == "attachment" for record in records),
                )

    def test_main_fork_copies_the_helper_response_and_answers_the_call(self):
        # The main conversation ran a command and then called the helper in one response, as
        # Claude Code 2.1.323 writes it: each block its own record, each result after its call.
        def record(uuid_, parent, kind, **fields):
            return {"type": kind, "uuid": uuid_, "parentUuid": parent, "isSidechain": False,
                    "sessionId": self.session_id, "cwd": "/tmp/main-cwd", "version": "2.1.323",
                    "timestamp": time.time(), **fields}
        response = {"id": "main-response", "role": "assistant", "stop_reason": "tool_use"}
        main = [
            record("brief", None, "user", message={"role": "user", "content": "Echo, then prepare."}),
            record("echo-call", "brief", "assistant", message={**response, "content": [
                {"type": "tool_use", "id": "call_echo", "name": "Bash", "input": {"command": "echo hi"}}]}),
            record("echo-result", "echo-call", "user", sourceToolAssistantUUID="echo-call",
                   message={"role": "user", "content": [
                       {"type": "tool_result", "tool_use_id": "call_echo", "content": "hi"}]}),
            record("helper-call", "echo-result", "assistant", message={**response, "content": [
                {"type": "tool_use", "id": "call_prepare", "name": "Bash", "input": {
                    "command": invocation_command("python3 super_subagent.py prepare 'Main child'")}}]}),
        ]
        self.write_parent(main)
        before = self.parent.read_bytes()
        with self.caller_environment():
            result = super_subagent.prepare_agent(self.prepare_args(
                description="Main child", model="inherit", fork_another_model=False, from_main=False))
        records = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assertEqual(self.parent.read_bytes(), before)
        reference, *copied, call_result, seed = records
        self.assertEqual(reference, {"type": "fork-context-ref", "agentId": result["agent_id"],
                                     "parentSessionId": self.session_id, "parentLastUuid": "brief"})
        self.assertEqual(copied, [{**entry, "isSidechain": True, "agentId": result["agent_id"]}
                                  for entry in main[1:]])
        self.assertEqual(call_result["parentUuid"], "helper-call")
        self.assertEqual(call_result["message"]["content"], [{
            "type": "tool_result", "tool_use_id": "call_prepare",
            "content": [{"type": "text", "text": super_subagent.FORK_STARTED_RESULT}]}])
        self.assertEqual(seed["parentUuid"], call_result["uuid"])
        self.assertEqual(seed["message"]["content"][0]["text"], super_subagent.fork_message(TEST_DIRECTIVE))
        self.assertEqual(result["copied_response_records"], 3)
        self.assertEqual(result["answered_tool_use_ids"], ["call_prepare"])
        self.assertEqual(result["send_message"]["message"], super_subagent.START_MESSAGE)

    def test_the_directive_comes_from_an_option_or_a_file(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        directive_file = self.root / "directive.txt"
        directive_file.write_text("Check the cache numbers.\nReport them.\n", encoding="utf-8")
        result = super_subagent.prepare_agent(self.prepare_args(
            directive=None, directive_file=str(directive_file), agent_id="afile-0123456789abcdef"))
        seed = json.loads(Path(result["jsonl"]).read_text().splitlines()[-1])
        self.assertEqual(seed["message"]["content"][0]["text"],
                         super_subagent.fork_message("Check the cache numbers.\nReport them."))
        cases = [
            ({"directive": None}, "needs its directive"),
            ({"directive": "  \n"}, "must not be empty"),
            ({"directive": None, "directive_file": str(self.root / "missing.txt")}, "cannot read --directive-file"),
        ]
        for number, (changes, message) in enumerate(cases):
            with self.subTest(changes=changes), self.assertRaisesRegex(super_subagent.UsageError, message):
                super_subagent.prepare_agent(self.prepare_args(agent_id=f"afail-{number:016x}", **changes))
        with self.assertRaisesRegex(super_subagent.UsageError, "--fresh takes its assignment"):
            super_subagent.prepare_agent(self.fresh_args(directive="Do it."))
        parser = super_subagent.build_parser()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["prepare", "x", "--directive", "a", "--directive-file", "b"])

    def test_prepare_from_worker_rejects_main_uuid_boundary(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        self.write_source_agent(source_id, self.source_fork_records(source_id))

        with self.assertRaisesRegex(
            super_subagent.UsageError, "valid only when preparing from main"
        ):
            super_subagent.prepare_agent(
                self.worker_prepare_args(parent_last_uuid="parent-root-uuid")
            )

    def test_prepare_from_worker_discovers_active_helper_invocation(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        self.write_source_agent(source_id, self.source_fork_records(source_id))

        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(from_agent_id=None)
            )

        self.assertEqual(result["source_agent_id"], source_id)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_prepare_from_worker_waits_for_delayed_caller_publication(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"

        def publish_source():
            time.sleep(0.1)
            self.write_source_agent(source_id, self.source_fork_records(source_id))

        publisher = threading.Thread(target=publish_source)
        publisher.start()
        try:
            with self.caller_environment():
                result = super_subagent.prepare_agent(
                    self.worker_prepare_args(
                        from_agent_id=None,
                        caller_discovery_timeout=1.0,
                    )
                )
        finally:
            publisher.join()

        self.assertEqual(result["source_agent_id"], source_id)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_prepare_ignores_stale_unresolved_call_while_current_call_is_published(self):
        description = "Continue the current caller"
        self.write_parent(
            [
                {"type": "user", "uuid": "parent-root-uuid", "parentUuid": None},
                {
                    "type": "assistant",
                    "uuid": "stale-prepare",
                    "parentUuid": "parent-root-uuid",
                    "timestamp": time.time() - 1.0,
                    "message": {
                        "id": "stale-response",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_stale_prepare",
                                "name": "Bash",
                                "input": {
                                    "command": invocation_command(
                                        "python3 super_subagent.py prepare "
                                        "'Continue the current caller'",
                                        TEST_STALE_INVOCATION_ID,
                                    )
                                },
                            }
                        ],
                        "stop_reason": "tool_use",
                    },
                },
            ]
        )
        top = self.project / self.session_id / "subagents"
        top.mkdir(parents=True)
        (top / "agent-abad-id-0123456789abcde.jsonl").write_text("{}\n")

        source_id = "acurrent-caller-0123456789abcdef"
        records = self.source_fork_records(source_id)
        records[-1]["message"]["content"][0]["input"]["command"] = invocation_command(
            "python3 super_subagent.py prepare 'Continue the current caller'"
        )

        def publish_current_source():
            time.sleep(0.6)
            records[-1]["timestamp"] = time.time()
            self.write_source_agent(source_id, records)

        publisher = threading.Thread(target=publish_current_source)
        started = time.monotonic()
        publisher.start()
        try:
            with self.caller_environment():
                result = super_subagent.prepare_agent(
                    self.worker_prepare_args(
                        description=description,
                        from_agent_id=None,
                        caller_discovery_timeout=2.0,
                    )
                )
        finally:
            publisher.join()
        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.55)
        self.assertEqual(result["source_agent_id"], source_id)
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_explicit_source_waits_for_the_late_call_record(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)
        records[-1]["message"]["content"][0]["input"]["command"] = invocation_command(
            "python3 super_subagent.py prepare 'Continue the source fork'"
        )
        # The source's file holds everything but the call record, which Claude Code writes after the
        # helper has started.
        self.write_source_agent(source_id, records[:-1])

        def publish_call():
            time.sleep(0.6)
            records[-1]["timestamp"] = time.time()
            self.write_source_agent(source_id, records)

        publisher = threading.Thread(target=publish_call)
        started = time.monotonic()
        publisher.start()
        try:
            with self.caller_environment():
                result = super_subagent.prepare_agent(
                    self.worker_prepare_args(from_agent_id=source_id, caller_discovery_timeout=2.0)
                )
        finally:
            publisher.join()
        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.55)
        self.assertEqual(result["copy_ends_with"], "the prepare call that created the child")
        self.assertEqual(result["prepare_call_in"], "source")
        self.assertEqual(result["answered_tool_use_ids"], ["call_active"])

    def test_explicit_source_without_its_call_record_is_copied_through_eof_after_the_wait(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)
        self.write_source_agent(source_id, records[:-1])
        started = time.monotonic()
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(from_agent_id=source_id, caller_discovery_timeout=0.3)
            )
        elapsed = time.monotonic() - started
        copied = [json.loads(line) for line in Path(result["jsonl"]).read_text(encoding="utf-8").splitlines()]

        self.assertGreaterEqual(elapsed, 0.25)
        self.assertEqual(result["copy_ends_with"], "the source's last message")
        self.assertEqual(result["prepare_call_in"], "not found in the source's or the main transcript within the discovery wait")
        self.assertEqual(result["answered_tool_use_ids"], [])
        self.assertIn(records[-2]["uuid"], [record.get("uuid") for record in copied])

    def main_prepare_call(self, command):
        """The main conversation's record of a Bash call that runs prepare."""
        return {
            "type": "assistant",
            "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "parentUuid": "parent-root-uuid",
            "timestamp": time.time(),
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "call_prepare_main", "name": "Bash",
                 "input": {"command": invocation_command(command)}}]},
        }

    def test_child_of_a_stopped_worker_prepared_by_main_ends_with_the_workers_last_message(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)[:-1]   # the worker stopped before any prepare call
        self.write_source_agent(source_id, records)
        self.write_parent([
            {"type": "user", "uuid": "parent-root-uuid", "parentUuid": None},
            self.main_prepare_call(
                "python3 super_subagent.py prepare 'Continue the source fork' --from-agent-id " + source_id),
        ])
        last_message = [r for r in records if r.get("type") in {"user", "assistant"} and r.get("agentId") == source_id][-1]
        started = time.monotonic()
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(from_agent_id=source_id, caller_discovery_timeout=3.0)
            )
        elapsed = time.monotonic() - started

        # Found in the main transcript, so the helper does not wait out the timeout for a record in the
        # worker's transcript that would never appear.
        self.assertLess(elapsed, 1.5)
        self.assertEqual(result["copy_ends_with"], "the source's last message")
        self.assertEqual(result["copy_end_uuid"], last_message["uuid"])
        self.assertEqual(result["prepare_call_in"], "main")
        self.assertEqual(result["answered_tool_use_ids"], [])

    def test_call_in_another_agents_transcript_is_not_read(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)[:-1]
        self.write_source_agent(source_id, records)
        other_id = "aother-worker-0123456789abcdef"
        other_call = dict(self.main_prepare_call(
            "python3 super_subagent.py prepare 'Continue the source fork' --from-agent-id " + source_id))
        other_call.update({"isSidechain": True, "agentId": other_id})
        self.write_source_agent(other_id, [other_call], name="other-worker")
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(from_agent_id=source_id, caller_discovery_timeout=0.3)
            )

        self.assertEqual(result["copy_ends_with"], "the source's last message")
        self.assertTrue(result["prepare_call_in"].startswith("not found"))

    def test_explicit_source_without_invocation_id_reports_that_no_call_was_looked_for(self):
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)[:-1]
        self.write_source_agent(source_id, records)
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(super_subagent.CALLER_INVOCATION_ENV, None)
            result = super_subagent.prepare_agent(self.worker_prepare_args(from_agent_id=source_id))

        self.assertEqual(result["copy_ends_with"], "the source's last message")
        self.assertTrue(result["prepare_call_in"].startswith("not looked for"))

    def test_command_detection_requires_an_executed_prepare_command(self):
        description = "Review the caller"
        self.assertFalse(
            super_subagent.command_invokes_prepare(
                "printf '%s' super_subagent.py prepare", description
            )
        )
        self.assertFalse(
            super_subagent.command_invokes_prepare(
                "rg super_subagent.py prepare .", description
            )
        )
        self.assertFalse(
            super_subagent.command_invokes_prepare(
                "python3 other.py super_subagent.py prepare", description
            )
        )
        self.assertTrue(
            super_subagent.command_invokes_prepare(
                "python3 /tmp/super_subagent.py prepare 'Review the caller'",
                description,
            )
        )
        self.assertTrue(
            super_subagent.command_invokes_prepare(
                "printf done && env X=1 python3 /tmp/super_subagent.py "
                "prepare 'Review the caller'",
                description,
            )
        )
        matching = invocation_command(
            "python3 /tmp/super_subagent.py prepare 'Review the caller'"
        )
        stale = invocation_command(
            "python3 /tmp/super_subagent.py prepare 'Review the caller'",
            TEST_STALE_INVOCATION_ID,
        )
        self.assertTrue(
            super_subagent.command_invokes_prepare(
                matching, description, TEST_CALLER_INVOCATION_ID
            )
        )
        self.assertFalse(
            super_subagent.command_invokes_prepare(
                stale, description, TEST_CALLER_INVOCATION_ID
            )
        )

    def test_prepare_main_uses_detected_invocation_boundary_after_append(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        active_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        branch_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        self.write_parent(
            [
                {"type": "user", "uuid": root_uuid, "parentUuid": None},
                {
                    "type": "assistant",
                    "uuid": active_uuid,
                    "parentUuid": root_uuid,
                    "message": {
                        "id": "active-response",
                        "role": "assistant",
                        "content": [],
                        "stop_reason": "tool_use",
                    },
                },
            ]
        )
        data = self.parent.read_bytes()
        invocation = super_subagent.PrepareInvocation(
            None,
            self.parent,
            active_uuid,
            "active-response",
            "call_prepare",
            root_uuid,
            None,
            source_bytes=data,
            response_offset=data.rindex(b"\n", 0, data.index(active_uuid.encode())) + 1,
        )

        def discover_then_append(*_args):
            selection = super_subagent.resolved_invocation(invocation)
            with self.parent.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": "assistant",
                            "uuid": branch_uuid,
                            "parentUuid": root_uuid,
                            "message": {
                                "id": "other-response",
                                "role": "assistant",
                                "content": [{"type": "text", "text": "other branch"}],
                                "stop_reason": "end_turn",
                            },
                        }
                    )
                    + "\n"
                )
            return selection

        with mock.patch.object(
            super_subagent,
            "discover_prepare_caller",
            side_effect=discover_then_append,
        ):
            result = super_subagent.prepare_agent(
                self.prepare_args(
                    description="Main child",
                    model="inherit",
                    fork_another_model=False,
                    from_main=False,
                )
            )
        records = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assertEqual(records[0]["parentLastUuid"], root_uuid)
        self.assertEqual([record.get("uuid") for record in records[1:-1]], [active_uuid])
        self.assertNotIn(branch_uuid, json.dumps(records))

    def test_prepare_main_handles_parallel_pending_tools(self):
        root_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        first_uuid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        prepare_uuid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        description = "Parallel main child"
        self.write_parent(
            [
                {"type": "user", "uuid": root_uuid, "parentUuid": None},
                {
                    "type": "assistant",
                    "uuid": first_uuid,
                    "parentUuid": root_uuid,
                    "message": {
                        "id": "parallel-response",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_other",
                                "name": "Read",
                                "input": {},
                            }
                        ],
                        "stop_reason": "tool_use",
                    },
                },
                {
                    "type": "assistant",
                    "uuid": prepare_uuid,
                    "parentUuid": first_uuid,
                    "timestamp": time.time(),
                    "message": {
                        "id": "parallel-response",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_prepare",
                                "name": "Bash",
                                "input": {
                                    "command": invocation_command(
                                        "python3 super_subagent.py prepare "
                                        "'Parallel main child'"
                                    )
                                },
                            }
                        ],
                        "stop_reason": "tool_use",
                    },
                },
            ]
        )
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.prepare_args(
                    description=description,
                    model="inherit",
                    fork_another_model=False,
                    from_main=False,
                )
            )
        reference = json.loads(Path(result["jsonl"]).read_text().splitlines()[0])
        self.assertEqual(reference["parentLastUuid"], root_uuid)

    def test_prepare_worker_keeps_turns_after_old_interrupted_call(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        description = "Continue after interruption"
        records = [
            {
                "type": "fork-context-ref",
                "agentId": source_id,
                "parentSessionId": self.session_id,
                "parentLastUuid": "parent-root-uuid",
            },
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "before"},
            },
            {
                "type": "assistant",
                "uuid": "old-tool",
                "parentUuid": "u1",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "old-response",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_old",
                            "name": "Bash",
                            "input": {
                                "command": invocation_command(
                                    "python3 super_subagent.py prepare "
                                    "'Continue after interruption'"
                                )
                            },
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
            {
                "type": "user",
                "uuid": "u2",
                "parentUuid": "old-tool",
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "later completed turn"},
            },
            {
                "type": "assistant",
                "uuid": "a2",
                "parentUuid": "u2",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "completed-response",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "completed"}],
                    "stop_reason": "end_turn",
                },
            },
            {
                "type": "assistant",
                "uuid": "current-tool",
                "parentUuid": "a2",
                "isSidechain": True,
                "agentId": source_id,
                "timestamp": time.time(),
                "message": {
                    "id": "current-response",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_current",
                            "name": "Bash",
                            "input": {
                                "command": invocation_command(
                                    "python3 super_subagent.py prepare "
                                    "'Continue after interruption'"
                                )
                            },
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
        ]
        self.write_source_agent(source_id, records)
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(
                    description=description,
                    from_agent_id=None,
                )
            )
        copied = [
            json.loads(line)
            for line in Path(result["jsonl"]).read_text().splitlines()[1:]
        ]
        rendered = json.dumps(copied)
        self.assertIn("later completed turn", rendered)
        self.assertIn("call_old", rendered)
        later = next(record for record in copied if record.get("message", {}).get("content") == "later completed turn")
        self.assertEqual(later["parentUuid"], "old-tool")
        # The interrupted call keeps its missing result; the current call is answered.
        self.assert_copied_history(records[1:], copied, source_id, result["agent_id"])
        self.assertEqual(result["answered_tool_use_ids"], ["call_current"])
        self.assertEqual(copied[-2]["message"]["content"][0]["tool_use_id"], "call_current")

    def test_prepare_worker_preserves_progress_alias_ancestry(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        records = self.source_fork_records(source_id)[:2]
        records.extend(
            [
                {
                    "type": "assistant",
                    "uuid": "tool-assistant",
                    "parentUuid": "source-user-1",
                    "isSidechain": True,
                    "agentId": source_id,
                    "message": {
                        "id": "tool-response",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_done",
                                "name": "Read",
                                "input": {},
                            }
                        ],
                        "stop_reason": "tool_use",
                    },
                },
                {
                    "type": "progress",
                    "uuid": "progress-alias",
                    "parentUuid": "tool-assistant",
                },
                {
                    "type": "user",
                    "uuid": "tool-result",
                    "parentUuid": "progress-alias",
                    "isSidechain": True,
                    "agentId": source_id,
                    "sourceToolAssistantUUID": "tool-assistant",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "call_done",
                                "content": "done",
                            }
                        ],
                    },
                },
                {
                    "type": "assistant",
                    "uuid": "completed",
                    "parentUuid": "tool-result",
                    "isSidechain": True,
                    "agentId": source_id,
                    "message": {
                        "id": "completed-response",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "complete"}],
                        "stop_reason": "end_turn",
                    },
                },
                {
                    "type": "assistant",
                    "uuid": "current",
                    "parentUuid": "completed",
                    "isSidechain": True,
                    "agentId": source_id,
                    "message": {
                        "id": "current-response",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_active",
                                "name": "Bash",
                                "input": {
                                    "command": (
                                        "python3 super_subagent.py prepare "
                                        "'Continue the source fork'"
                                    )
                                },
                            }
                        ],
                        "stop_reason": "tool_use",
                    },
                },
            ]
        )
        self.write_source_agent(source_id, records)
        result = super_subagent.prepare_agent(self.worker_prepare_args())
        copied = [
            json.loads(line)
            for line in Path(result["jsonl"]).read_text().splitlines()[1:]
        ]
        progress = next(record for record in copied if record.get("type") == "progress")
        tool_result = next(record for record in copied if record.get("uuid") != progress["uuid"] and record.get("type") == "user" and super_subagent.message_tool_result_ids(record))
        self.assertNotIn("agentId", progress)
        self.assertNotIn("isSidechain", progress)
        self.assert_copied_history(records[1:-1], copied, source_id, result["agent_id"])
        self.assertEqual(tool_result["parentUuid"], progress["uuid"])

    def test_prepare_worker_preserves_compact_metadata_uuids(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "asource-fork-0123456789abcdef"
        records = [
            {
                "type": "fork-context-ref",
                "agentId": source_id,
                "parentSessionId": self.session_id,
                "parentLastUuid": "parent-root-uuid",
            },
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "before compact"},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "u1",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "a1-response",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "before"}],
                    "stop_reason": "end_turn",
                },
            },
            {
                "type": "system",
                "subtype": "compact_boundary",
                "uuid": "compact",
                "parentUuid": None,
                "logicalParentUuid": "a1",
                "isSidechain": True,
                "agentId": source_id,
                "compactMetadata": {
                    "preservedSegment": {
                        "headUuid": "u1",
                        "anchorUuid": "a1",
                        "tailUuid": "a1",
                    },
                    "preservedMessages": {
                        "anchorUuid": "a1",
                        "uuids": ["u1", "a1"],
                        "allUuids": ["u1", "a1"],
                    },
                },
            },
            {
                "type": "user",
                "uuid": "u2",
                "parentUuid": "compact",
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "after compact"},
            },
            {
                "type": "assistant",
                "uuid": "a2",
                "parentUuid": "u2",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "a2-response",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "complete"}],
                    "stop_reason": "end_turn",
                },
            },
            {
                "type": "assistant",
                "uuid": "current",
                "parentUuid": "a2",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "current-response",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_active",
                            "name": "Bash",
                            "input": {
                                "command": invocation_command(
                                    "python3 super_subagent.py prepare "
                                    "'Continue the source fork'"
                                )
                            },
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
        ]
        self.write_source_agent(source_id, records)
        result = super_subagent.prepare_agent(self.worker_prepare_args())
        copied = [
            json.loads(line)
            for line in Path(result["jsonl"]).read_text().splitlines()[1:]
        ]
        target_uuids = {record["uuid"] for record in copied}
        source_uuids = {record["uuid"] for record in records if "uuid" in record}
        compact = next(record for record in copied if record.get("subtype") == "compact_boundary")["compactMetadata"]
        nested = [
            compact["preservedSegment"][key]
            for key in ("headUuid", "anchorUuid", "tailUuid")
        ] + [
            compact["preservedMessages"]["anchorUuid"],
            *compact["preservedMessages"]["uuids"],
            *compact["preservedMessages"]["allUuids"],
        ]
        self.assertTrue(set(nested) <= target_uuids)
        self.assertTrue(set(nested) <= source_uuids)
        self.assert_copied_history(records[1:-1], copied, source_id, result["agent_id"])

    def test_prepare_general_worker_without_fork_reference(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "ageneral-worker-0123456789abcdef"
        records = [
            {
                "type": "user",
                "uuid": "u1",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": source_id,
                "message": {"role": "user", "content": "general-only-fact"},
            },
            {
                "type": "assistant",
                "uuid": "a1",
                "parentUuid": "u1",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "complete",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done"}],
                    "stop_reason": "end_turn",
                },
            },
            {
                "type": "assistant",
                "uuid": "current",
                "parentUuid": "a1",
                "isSidechain": True,
                "agentId": source_id,
                "message": {
                    "id": "current-response",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "call_active",
                            "name": "Bash",
                            "input": {
                                "command": invocation_command(
                                    "python3 super_subagent.py prepare "
                                    "'Continue the source fork'"
                                )
                            },
                        }
                    ],
                    "stop_reason": "tool_use",
                },
            },
        ]
        self.write_source_agent(
            source_id,
            records,
            metadata={"agentType": "general-purpose", "spawnDepth": 2},
        )
        result = super_subagent.prepare_agent(
            self.worker_prepare_args(from_agent_id=source_id)
        )
        copied = [json.loads(line) for line in Path(result["jsonl"]).read_text().splitlines()]
        self.assertNotEqual(copied[0].get("type"), "fork-context-ref")
        self.assertIn("general-only-fact", json.dumps(copied))
        self.assertIn(
            super_subagent.FORK_BOILERPLATE,
            copied[-1]["message"]["content"][0]["text"],
        )
        metadata = json.loads(Path(result["meta"]).read_text())
        self.assertEqual(metadata["spawnDepth"], 3)
        self.assertEqual(metadata["agentType"], "general-purpose")
        self.assertNotIn("isFork", metadata)

    def general_worker_metadata(self, **changes):
        # What Claude Code 2.1.323 writes for a general-purpose worker started in the
        # background by the Agent tool with model haiku.
        return {
            "agentType": "general-purpose", "isBuiltIn": True, "description": "worker",
            "toolUseId": "toolu_01Kjq4tiR38RBE4wa9yPp439", "spawnDepth": 1,
            "requestShape": "background", "requestNonInteractive": True, "model": "haiku",
            "pickedEffortModel": "claude-haiku-5-5", "effort": "low",
            "launchedWithDefaults": True, "finished": True, **changes,
        }

    def prepare_child_of(self, metadata, **changes):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "ageneral-worker-0123456789abcdef"
        records = [r for r in self.source_fork_records(source_id) if r.get("type") != "fork-context-ref"]
        self.write_source_agent(source_id, records, metadata=metadata)
        result = super_subagent.prepare_agent(self.worker_prepare_args(from_agent_id=source_id, **changes))
        return result, json.loads(Path(result["meta"]).read_text())

    def test_child_of_a_general_worker_resumes_as_its_agent_type(self):
        # A resumed fork takes its tools, model and identity line from whoever resumes it, so a
        # child of a general-purpose worker that the main conversation starts would not send the
        # worker's prefix. The child takes the source's type and resume settings instead.
        result, metadata = self.prepare_child_of(self.general_worker_metadata())
        self.assertEqual(metadata, {
            "agentType": "general-purpose", "isBuiltIn": True, "model": "haiku",
            "pickedEffortModel": "claude-haiku-5-5", "effort": "low",
            "requestShape": "background", "requestNonInteractive": True,
            "description": "Continue the source fork", "name": "continue-source-fork",
            "spawnDepth": 2, "parentAgentId": "ageneral-worker-0123456789abcdef",
        })
        self.assertEqual(result["mode"], "fork")
        self.assertEqual(result["agent_type"], "general-purpose")
        self.assertEqual(result["model"], "haiku")

    def test_child_of_a_specialized_worker_keeps_the_type_and_omits_absent_settings(self):
        result, metadata = self.prepare_child_of({"agentType": "Explore", "spawnDepth": 2})
        self.assertEqual(
            {key: metadata.get(key) for key in ("agentType", "isFork", "model", "spawnDepth")},
            {"agentType": "Explore", "isFork": None, "model": None, "spawnDepth": 3},
        )
        self.assertEqual(result["model"], "inherit")

    def test_child_of_a_general_worker_on_another_model(self):
        result, metadata = self.prepare_child_of(
            self.general_worker_metadata(), model="gpt-6.1-sol", fork_another_model=True,
        )
        self.assertEqual(metadata["agentType"], "general-purpose")
        self.assertEqual(metadata["model"], "gpt-6.1-sol")
        self.assertNotIn("pickedEffortModel", metadata)
        self.assertEqual(metadata["requestNonInteractive"], True)
        self.assertEqual(result["mode"], "fork-another-model")

    def test_child_of_a_fork_is_a_fork(self):
        self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
        source_id = "asource-fork-0123456789abcdef"
        self.write_source_agent(source_id, self.source_fork_records(source_id))
        result = super_subagent.prepare_agent(self.worker_prepare_args(from_agent_id=source_id))
        child = json.loads(Path(result["meta"]).read_text())
        self.assertEqual(
            {key: child.get(key) for key in ("agentType", "isFork", "model", "spawnDepth")},
            {"agentType": "fork", "isFork": True, "model": "inherit", "spawnDepth": 2},
        )
        self.assertNotIn("requestNonInteractive", child)

    def test_a_source_without_a_spawn_depth_is_one_deeper_than_its_parent(self):
        # What Claude Code 2.1.323 writes for a skill that runs as a forked agent in the
        # foreground: no spawnDepth, and parentAgentId when an agent ran the skill.
        skill = {"agentType": "general-purpose", "isBuiltIn": True,
                 "requestShape": "foreground", "requestNonInteractive": False}
        _, metadata = self.prepare_child_of(skill)
        self.assertEqual(metadata["spawnDepth"], 2)

        runner_id = "arunner-worker-0123456789abcdef"
        self.write_source_agent(runner_id, [], metadata=self.general_worker_metadata(spawnDepth=2))
        _, metadata = self.prepare_child_of({**skill, "parentAgentId": runner_id},
                                            agent_id="achild-of-skill-0123456789abcdef")
        self.assertEqual(metadata["spawnDepth"], 4)

        with self.assertRaisesRegex(super_subagent.UsageError, "cannot count the spawn depth"):
            self.prepare_child_of({**skill, "parentAgentId": "aunknown-agent-0123456789abcdef"},
                                  agent_id="achild-of-unknown-0123456789abcdef")

    def test_a_source_without_readable_metadata_is_refused(self):
        source_id = "asource-fork-0123456789abcdef"
        for number, metadata in enumerate((None, "not json", {"spawnDepth": 1})):
            with self.subTest(metadata=metadata):
                self.write_parent([{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}])
                source = self.write_source_agent(source_id, self.source_fork_records(source_id),
                                                 metadata=metadata if isinstance(metadata, dict) else None)
                meta_path = source.with_name(f"agent-{source_id}.meta.json")
                if metadata is None:
                    meta_path.unlink()
                elif isinstance(metadata, str):
                    meta_path.write_text(metadata)
                with self.assertRaisesRegex(super_subagent.UsageError, "metadata"):
                    super_subagent.prepare_agent(self.worker_prepare_args(
                        from_agent_id=source_id, agent_id=f"achild-{number:016x}"))
                self.assertFalse(source.with_name(f"agent-achild-{number:016x}.jsonl").exists())

    def test_prepare_finds_worker_inside_workflow_directory(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        source_id = "aworkflow-worker-0123456789abcdef"
        workflow = (
            self.project
            / self.session_id
            / "subagents"
            / "workflows"
            / "wf_worker_test"
        )
        self.write_source_agent(
            source_id,
            self.source_fork_records(source_id),
            metadata={"agentType": "fork", "isFork": True, "spawnDepth": 2},
            directory=workflow,
        )
        with self.caller_environment():
            result = super_subagent.prepare_agent(
                self.worker_prepare_args(
                    from_agent_id=None,
                    description="Continue the source fork",
                )
            )
        self.assertEqual(result["source_agent_id"], source_id)
        metadata = json.loads(Path(result["meta"]).read_text())
        self.assertEqual(metadata["spawnDepth"], 3)

        explicit = super_subagent.prepare_agent(
            self.worker_prepare_args(
                from_agent_id=source_id,
                agent_id="aexplicit-workflow-child-0123456789abcdef",
                spawn_depth=7,
            )
        )
        explicit_metadata = json.loads(Path(explicit["meta"]).read_text())
        self.assertEqual(explicit["source_agent_id"], source_id)
        self.assertEqual(explicit_metadata["spawnDepth"], 7)

    def make_workflow_agent(self, run_id, agent_id, metadata=None, records=None):
        source = self.project / self.session_id / "subagents" / "workflows" / run_id
        source.mkdir(parents=True, exist_ok=True)
        stored_records = records if records is not None else [
            {
                "type": "user",
                "uuid": f"uuid-{agent_id}",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": agent_id,
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "resume me"}],
                },
            },
            {
                "type": "assistant",
                "uuid": f"assistant-{agent_id}",
                "parentUuid": f"uuid-{agent_id}",
                "isSidechain": True,
                "agentId": agent_id,
                "timestamp": "2026-01-01T00:00:01Z",
                "message": {
                    "id": f"response-{agent_id}",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "ready"}],
                    "stop_reason": "end_turn",
                },
            },
        ]
        (source / f"agent-{agent_id}.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in stored_records)
        )
        (source / f"agent-{agent_id}.meta.json").write_text(
            json.dumps(metadata or {"agentType": "workflow-subagent"}) + "\n"
        )
        return source

    def test_link_workflow_creates_relative_links_and_is_idempotent(self):
        self.write_parent(
            [{"type": "user", "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        )
        run_id = "wf_01234567-abc"
        source = self.make_workflow_agent(run_id, "a1111111111111111")

        first = super_subagent.link_workflow_agents(self.link_args(run_id))
        second = super_subagent.link_workflow_agents(self.link_args(run_id))
        linked = first["agents"][0]
        destination_jsonl = Path(linked["jsonl"])
        destination_meta = Path(linked["meta"])

        self.assertEqual(first, second)
        self.assertTrue(destination_jsonl.is_symlink())
        self.assertTrue(destination_meta.is_symlink())
        self.assertFalse(os.readlink(destination_jsonl).startswith("/"))
        self.assertEqual(
            destination_jsonl.resolve(),
            (source / "agent-a1111111111111111.jsonl").resolve(),
        )

    def test_link_workflow_model_override_preserves_source_metadata(self):
        self.write_parent(
            [{"type": "user", "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        )
        run_id = "wf_01234567-abc"
        source_metadata = {
            "agentType": "fork",
            "isFork": True,
            "model": "inherit",
            "customField": "keep",
        }
        source = self.make_workflow_agent(
            run_id, "a1111111111111111", source_metadata
        )

        result = super_subagent.link_workflow_agents(
            self.link_args(run_id, model="gpt-5.6-terra")
        )
        destination_meta = Path(result["agents"][0]["meta"])
        resumed_metadata = json.loads(destination_meta.read_text())

        self.assertFalse(destination_meta.is_symlink())
        self.assertEqual(resumed_metadata["model"], "gpt-5.6-terra")
        self.assertNotIn("isFork", resumed_metadata)
        self.assertEqual(resumed_metadata["agentType"], "general-purpose")
        self.assertEqual(resumed_metadata["customField"], "keep")
        self.assertEqual(
            json.loads(
                (source / "agent-a1111111111111111.meta.json").read_text()
            ),
            source_metadata,
        )
        self.assertEqual(stat.S_IMODE(destination_meta.stat().st_mode), 0o600)

        destination_meta.write_text(json.dumps(resumed_metadata, sort_keys=True) + "\n")
        repeated = super_subagent.link_workflow_agents(
            self.link_args(run_id, model="gpt-5.6-terra")
        )
        self.assertEqual(repeated["agents"][0]["agent_id"], "a1111111111111111")

    def test_link_workflow_preflights_every_destination(self):
        self.write_parent(
            [{"type": "user", "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        )
        run_id = "wf_01234567-abc"
        self.make_workflow_agent(run_id, "a1111111111111111")
        self.make_workflow_agent(run_id, "a2222222222222222")
        top = self.project / self.session_id / "subagents"
        conflict = top / "agent-a2222222222222222.meta.json"
        conflict.write_text("different\n")

        with self.assertRaisesRegex(super_subagent.UsageError, "destination already differs"):
            super_subagent.link_workflow_agents(self.link_args(run_id))

        self.assertFalse((top / "agent-a1111111111111111.jsonl").exists())
        self.assertFalse((top / "agent-a1111111111111111.meta.json").exists())
        self.assertEqual(conflict.read_text(), "different\n")

    def test_link_workflow_rolls_back_created_destinations_on_publish_failure(self):
        self.write_parent(
            [{"type": "user", "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        )
        run_id = "wf_01234567-abc"
        source = self.make_workflow_agent(run_id, "a1111111111111111")
        self.make_workflow_agent(run_id, "a2222222222222222")
        self.make_workflow_agent(run_id, "a3333333333333333")
        top = self.project / self.session_id / "subagents"

        existing_jsonl = top / "agent-a1111111111111111.jsonl"
        existing_meta = top / "agent-a1111111111111111.meta.json"
        existing_jsonl.symlink_to(
            os.path.relpath(
                source / "agent-a1111111111111111.jsonl", existing_jsonl.parent
            )
        )
        existing_meta.symlink_to(
            os.path.relpath(
                source / "agent-a1111111111111111.meta.json", existing_meta.parent
            )
        )

        original_symlink_to = Path.symlink_to

        def fail_last_jsonl(destination, target, target_is_directory=False):
            if destination.name == "agent-a3333333333333333.jsonl":
                raise OSError("injected publication failure")
            return original_symlink_to(destination, target, target_is_directory)

        with mock.patch.object(Path, "symlink_to", new=fail_last_jsonl):
            with self.assertRaisesRegex(OSError, "injected publication failure"):
                super_subagent.link_workflow_agents(self.link_args(run_id))

        self.assertTrue(existing_jsonl.is_symlink())
        self.assertTrue(existing_meta.is_symlink())
        self.assertEqual(
            existing_jsonl.resolve(),
            (source / "agent-a1111111111111111.jsonl").resolve(),
        )
        self.assertEqual(
            existing_meta.resolve(),
            (source / "agent-a1111111111111111.meta.json").resolve(),
        )
        for agent_id in ("a2222222222222222", "a3333333333333333"):
            self.assertFalse((top / f"agent-{agent_id}.jsonl").exists())
            self.assertFalse((top / f"agent-{agent_id}.jsonl").is_symlink())
            self.assertFalse((top / f"agent-{agent_id}.meta.json").exists())
            self.assertFalse((top / f"agent-{agent_id}.meta.json").is_symlink())

    def test_link_workflow_rejects_foreign_session_directory(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        other_session = "99999999-8888-4777-8666-555555555555"
        foreign = (
            self.project
            / other_session
            / "subagents"
            / "workflows"
            / "wf_foreign"
        )
        foreign.mkdir(parents=True)
        agent_id = "aforeign-workflow-0123456789abcdef"
        self.write_source_agent(
            agent_id,
            [
                {
                    "type": "user",
                    "uuid": "foreign-user",
                    "parentUuid": None,
                    "isSidechain": True,
                    "agentId": agent_id,
                }
            ],
            directory=foreign,
        )
        with self.assertRaisesRegex(
            super_subagent.UsageError, "selected parent session"
        ):
            super_subagent.link_workflow_agents(self.link_args(str(foreign)))

    def test_link_workflow_rejects_foreign_fork_reference(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        agent_id = "aforeign-reference-0123456789abcdef"
        records = [
            {
                "type": "fork-context-ref",
                "agentId": agent_id,
                "parentSessionId": "another-session",
                "parentLastUuid": "parent-root-uuid",
            },
            {
                "type": "user",
                "uuid": "workflow-user",
                "parentUuid": None,
                "isSidechain": True,
                "agentId": agent_id,
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "resume me"}],
                },
            },
        ]
        self.make_workflow_agent("wf_foreign_ref", agent_id, records=records)
        with self.assertRaisesRegex(
            super_subagent.UsageError, "another parent session"
        ):
            super_subagent.link_workflow_agents(self.link_args("wf_foreign_ref"))

    def test_link_workflow_rejects_unresumable_sources(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        cases = (
            ("wf_empty", "aempty-workflow-0123456789abcdef", [], {"agentType": "fork"}),
            (
                "wf_wrong_agent",
                "awrong-agent-0123456789abcdef",
                [
                    {
                        "type": "user",
                        "uuid": "wrong-user",
                        "parentUuid": None,
                        "isSidechain": True,
                        "agentId": "a-different-agent",
                        "timestamp": "2026-01-01T00:00:00Z",
                    }
                ],
                {"agentType": "fork"},
            ),
            (
                "wf_no_timestamp",
                "ano-timestamp-0123456789abcdef",
                [
                    {
                        "type": "user",
                        "uuid": "untimestamped-user",
                        "parentUuid": None,
                        "isSidechain": True,
                        "agentId": "ano-timestamp-0123456789abcdef",
                    }
                ],
                {"agentType": "fork"},
            ),
        )
        for run_id, agent_id, records, metadata in cases:
            with self.subTest(run_id=run_id):
                self.make_workflow_agent(run_id, agent_id, metadata, records)
                with self.assertRaisesRegex(
                    super_subagent.UsageError, "no exact-ID sidechain record"
                ):
                    super_subagent.link_workflow_agents(self.link_args(run_id))

        user_only_id = "auser-only-workflow-0123456789abcdef"
        self.make_workflow_agent(
            "wf_user_only",
            user_only_id,
            {"agentType": "fork"},
            [
                {
                    "type": "user",
                    "uuid": "user-only",
                    "parentUuid": None,
                    "isSidechain": True,
                    "agentId": user_only_id,
                    "timestamp": "2026-01-01T00:00:00Z",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "enough to resume"}],
                    },
                }
            ],
        )
        linked_user_only = super_subagent.link_workflow_agents(
            self.link_args("wf_user_only")
        )
        self.assertTrue(Path(linked_user_only["agents"][0]["jsonl"]).is_symlink())

        missing_parent_id = "amissing-parent-0123456789abcdef"
        self.make_workflow_agent(
            "wf_missing_parent",
            missing_parent_id,
            {"agentType": "fork"},
            [
                {
                    "type": "user",
                    "uuid": "latest-user",
                    "parentUuid": "absent-parent",
                    "isSidechain": True,
                    "agentId": missing_parent_id,
                    "timestamp": "2026-01-01T00:00:00Z",
                }
            ],
        )
        with self.assertRaisesRegex(
            super_subagent.UsageError, "missing parent UUID"
        ):
            super_subagent.link_workflow_agents(
                self.link_args("wf_missing_parent")
            )

        malformed_id = "amalformed-meta-0123456789abcdef"
        malformed = self.make_workflow_agent("wf_malformed", malformed_id)
        (malformed / f"agent-{malformed_id}.meta.json").write_text("not-json\n")
        with self.assertRaisesRegex(
            super_subagent.UsageError, "cannot read workflow metadata"
        ):
            super_subagent.link_workflow_agents(self.link_args("wf_malformed"))

        non_object_id = "anon-object-meta-0123456789abcdef"
        non_object = self.make_workflow_agent("wf_non_object", non_object_id)
        (non_object / f"agent-{non_object_id}.meta.json").write_text("[]\n")
        with self.assertRaisesRegex(
            super_subagent.UsageError, "metadata is not a JSON object"
        ):
            super_subagent.link_workflow_agents(self.link_args("wf_non_object"))

    def test_publish_agent_files_never_replaces_racing_destination(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        agent_id = "aracing-destination-0123456789abcdef"
        args = self.prepare_args(
            agent_id=agent_id,
            model="inherit",
            fork_another_model=False,
        )
        subagents = self.project / self.session_id / "subagents"
        competing_meta = subagents / f"agent-{agent_id}.meta.json"
        original_link = os.link
        created = False

        def create_competitor_before_link(source, destination, *link_args, **link_kwargs):
            nonlocal created
            destination = Path(destination)
            if destination == competing_meta and not created:
                competing_meta.write_text("competitor\n")
                created = True
            return original_link(source, destination, *link_args, **link_kwargs)

        with mock.patch.object(
            super_subagent.os,
            "link",
            side_effect=create_competitor_before_link,
        ):
            with self.assertRaisesRegex(
                super_subagent.UsageError, "metadata already exists"
            ):
                super_subagent.prepare_agent(args)
        self.assertEqual(competing_meta.read_text(), "competitor\n")
        self.assertFalse((subagents / f"agent-{agent_id}.jsonl").exists())

    def test_publish_agent_files_rolls_back_metadata_after_transcript_failure(self):
        self.write_parent(
            [{"type": "user", "uuid": "parent-root-uuid", "parentUuid": None}]
        )
        agent_id = "atranscript-failure-0123456789abcdef"
        args = self.prepare_args(
            agent_id=agent_id,
            model="inherit",
            fork_another_model=False,
        )
        subagents = self.project / self.session_id / "subagents"
        original_link = os.link

        def fail_transcript_link(source, destination, *link_args, **link_kwargs):
            if str(destination).endswith(".jsonl"):
                raise OSError("injected transcript publication failure")
            return original_link(source, destination, *link_args, **link_kwargs)

        with mock.patch.object(
            super_subagent.os,
            "link",
            side_effect=fail_transcript_link,
        ):
            with self.assertRaisesRegex(OSError, "injected transcript"):
                super_subagent.prepare_agent(args)
        self.assertFalse((subagents / f"agent-{agent_id}.meta.json").exists())
        self.assertFalse((subagents / f"agent-{agent_id}.jsonl").exists())

        result = super_subagent.prepare_agent(args)
        self.assertTrue(Path(result["meta"]).is_file())
        self.assertTrue(Path(result["jsonl"]).is_file())


if __name__ == "__main__":
    unittest.main()
