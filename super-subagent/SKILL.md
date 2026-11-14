---
name: super-subagent
description: Prepare fresh non-fork subagents on non-Claude models, whose model IDs the regular Agent tool cannot select, then start them with SendMessage. Also prepares same-model context-inheriting forks and links workflow agents for resumption. Use for fresh GPT or other provider workers, a super subagent, a child of another worker, or recovery of workflow subagents.
---

# Super subagent

The regular `Agent` tool selects Claude models only. Use this helper to prepare a fresh, non-fork subagent on a non-Claude model. It writes the agent files and prints the ID to start with `SendMessage`.

## Fresh workers

```bash
python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py prepare \
  "Review the proxy retirement tests" --fresh --model gpt-6.1-sol
```

Then start it with a self-contained assignment:

```text
SendMessage({to: "<agent_id>", message: "<self-contained assignment>"})
```

`--fresh` requires an explicit model ID and creates a regular `general-purpose` agent with one bootstrap message. It does not inherit conversation history, copy a worker transcript, or read the parent transcript's contents. Its model is stored in the agent metadata and remains selected on later `SendMessage` resumes. Prepare fresh workers through this command rather than calling the Python publisher functions yourself.

The helper uses `CLAUDE_CODE_SESSION_ID` to locate the session that owns the new agent. `--session-id` and `--parent-jsonl` can select that session explicitly; they do not supply context in fresh mode. Fresh preparation does not use caller discovery, so it needs neither an invocation ID nor an active Bash tool call. `--from-main`, `--from-agent-id`, `--from-agent-name`, `--parent-last-uuid` and `--fork-another-model` do not apply to `--fresh`.

### Reuse project grounding

For repeated work in a project, prepare one fresh GPT worker and give it a light grounding assignment: read the project instructions, locate the relevant files and learn the interfaces it will use. Resume that worker with `SendMessage` for later assignments on the same model. The initial grounding is paid for once; subsequent requests read the unchanged prefix from the prompt cache. GPT's long cache retention makes this useful across gaps between assignments.

Keep the reusable grounding prefix light. The whole parent conversation or a worker's accumulated implementation history is not project grounding. If preparing children from it, use a dedicated worker that stopped after grounding: `--from-agent-id` copies the selected worker's entire recorded history.

For Claude workers, another pattern to test is one-hour caching for the grounding step, followed by five-minute caching for later work. Configure the TTL through the client's cache controls and check its usage counters after switching to establish that the grounding prefix is still being read from cache. Scope the TTL change to the intended worker; an environment setting shared by a process also affects its other in-process workers.

## Context-inheriting forks

Omit `--fresh` when the task needs inherited context. A fork keeps its parent's model. For a different model, prepare a fresh worker and provide its assignment explicitly.

For every automatic fork call, choose a fresh 32-character lowercase hexadecimal invocation ID. Put its literal value in the environment assignment in the same Bash tool call. Choose the value yourself; never ask the user for it or reuse the example below. The helper refuses an ID that a finished prepare call in the session already used.

```bash
SUPER_SUBAGENT_INVOCATION_ID=7c5e3f4918a2d6b04e9f1a7c3d8b2650 \
  python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py prepare \
  "DESCRIPTION"
```

Then start it:

```text
SendMessage({to: "<agent_id>", message: "<directive>"})
```

The helper never edits the parent or source transcript. New files use mode `0600` and are published with atomic no-replace hard links, so a destination created concurrently is not overwritten. Ordinary errors and handled signals remove files published by the failed invocation. SIGKILL or power loss between the two file publications can still leave one file because the helper has no recovery journal.

## Caller selection

Without `--fresh`, `prepare` selects its source automatically:

- From the main conversation, it writes `fork-context-ref` plus a seed sidechain message. Claude Code loads the main prefix from the session JSONL.
- From an existing worker, it copies the recorded history through the running helper call, answers that call, and retargets its `agentId` fields. It retains the original UUIDs, prompt IDs and root `fork-context-ref` when one exists. General-purpose and specialized workers without that record are also supported.

The helper identifies the caller from the exact active assistant response containing the unresolved Bash invocation. It parses shell command positions rather than matching arbitrary argument text, checks the main transcript, top-level workers, and workflow workers, and requires the invocation ID from the helper's environment assignment to match the recorded command. A recent interrupted call therefore cannot be selected while the current tool call is still being written. Automatic selection also requires a parseable timestamp written no more than ten seconds before this helper process started. It waits up to five seconds by default for Claude Code to publish the current tool call, then requires exactly one caller.

Caller lookup searches the file bytes for the nonce and decodes matching candidate records and the current exchange needed to verify them. A mention in prose, a tool result, a quoted argument or a shell comment does not identify a caller: the nonce must be assigned to the actual helper command in an assistant's Bash tool call. Literal simple commands and sequences joined by shell operators or newlines are supported. Execution inside compound shell programs, such as functions, here-documents and command substitutions, is not inferred; choose an explicit source for those.

Main preparation uses the boundary already resolved by discovery. An explicit `--parent-last-uuid` is looked up by that UUID, and the record's own `uuid` must match. Unrelated historical rows are not decoded or validated, and the reference does not include a whole-history message count. A malformed matching record reports its file and physical row number. If discovery ends without a caller and a transcript read failed, its diagnostic includes that failure.

A selected worker's history is decoded for copying, retaining the recorded order, content and references. That reader ignores empty rows and NUL/JSON-whitespace padding but still rejects genuinely malformed JSON in the copied data. An unfinished final row without a newline is left for a later read.

Use an explicit source when automatic detection is unavailable or ambiguous:

```text
--from-main
--from-agent-id AGENT_ID
--from-agent-name NAME
```

Automatic selection stops with an error when the invocation ID is absent or malformed rather than guessing from unresolved calls. A manually entered helper command that omits the environment assignment must use one of the explicit source options. `--from-agent-name` must match exactly one metadata file. `--from-agent-id` is unambiguous.

## Fork another worker

Any caller can prepare a child from another worker's completed context:

```bash
python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py prepare \
  "Continue their investigation" \
  --from-agent-id aSOURCE_AGENT_ID
```

Use `--from-agent-name NAME` instead when the name identifies exactly one worker. The source may be a top-level or workflow worker in the current session. The helper reads the source transcript, writes the history into the new child's files with the child's agent ID, and does not modify the source.

Change the discovery wait with:

```text
--caller-discovery-timeout SECONDS
```

The value must be greater than zero and no more than 60 seconds.

## Worker context copying

When the caller is a worker, `prepare` copies its recorded history in file order. The only historical field it changes is a top-level `agentId` that names the source worker: it replaces that value with the child's ID. This includes `fork-context-ref` and content-replacement records.

The loader reads each agent file separately and selects messages and fork references by `agentId`. The copy therefore keeps the original `uuid`, `promptId`, `parentUuid`, `logicalParentUuid`, `sourceToolAssistantUUID`, and compaction references. It also keeps non-message records, repeated records, historical interrupted exchanges, and the recorded order of blocks and results. It does not sort, repair, or relink historical turns.

The helper copies a worker's history through its active invocation, so the child sees the call that created it. The copy holds every record from the start of the file through the helper call's record. Of the records written after it, the copy holds the rest of the same response, the results of that response's calls and any record that one of these names as its parent; records of the worker's next turn are left out. Each call of that response without a result in the copy gets one, in the words Claude Code 2.1.323 writes into the history of its own forks: the helper call's result is "This call started a fork, and that fork is you. The call's other work and its result belong to the parent.", and every other call's is "This is the parent's call, not yours. It may not have run yet, and its result goes to the parent." These results are required: when Claude Code resumes an agent, it drops an assistant record whose calls have no results. The added records chain one after another and end with the bootstrap, so the bootstrap is the record Claude Code resumes from. An explicitly selected source without a matched helper invocation is copied through the end of the file, and the child's instruction attaches to its last recorded user or assistant message. The source file stays unchanged.

Every child prepared from a worker receives a final user-role bootstrap after the copied history:

> You are the child created by the parent's completed execution of the
> super-subagent workflow.
>
> Everything before this message is inherited reference.
> Execute the following directive from the parent yourself.

It tells the child that the helper call above it, answered as the call that started a fork, was the step that created it. A general-purpose or specialized worker without `fork-context-ref` receives the ordinary fork boilerplate in the same bootstrap; its rule against spawning names both the Agent tool and `super_subagent.py prepare`.

The copy keeps the helper call because a child that sees its brief's helper step requested and not run takes that step as its own and runs the helper again, preparing another child. With the call and its result in the copy, no child ran the helper again in nineteen live runs on 2.1.323 with Haiku and Sonnet workers, eight started by the worker and eleven by the main conversation, with general-purpose and fork workers. The children still read the rest of the brief as their own: thirteen of the nineteen reported that the helper call printed no agent id. In one of the eight runs that the worker started, the child took the bootstrap and the worker's message, which follow the helper call's result in the same request message, for tool output and did not follow its directive.

The helper also refuses an invocation ID that a finished prepare call in the session already used, wherever that call is recorded. A child's copy holds the helper call with its invocation ID, so a child that runs the copied command again gets an error saying that a prepare command copied from a transcript must not be repeated, and no agent is prepared. Historical parent links and compaction references are left for the Claude Code loader to interpret. Content that the running model has not written to the transcript cannot be copied.

`--parent-last-uuid UUID` selects an earlier complete boundary when the source is the main conversation. It is invalid when the source is a worker.

### The child's prompt snapshot and agent type

The child's first request reads the source's prompt prefix from the prompt cache when it sends the same system prompt, tools and model as the source's request whose response called the helper, followed by the same copied history.

Claude Code takes the system prompt, the identity line at its head and the declared tools of an agent's requests from the latest `prompt_snapshot` attachment in the agent's history: its `systemPrompt`, `cliPrefix` and `tools`. An agent's first snapshot holds the system prompt only. Claude Code writes the snapshot again, with the identity line and the tools its request sent, once the tool calls of a response have finished; when the helper call is in that response, this happens after the copy is made. The helper therefore appends to the copy the snapshot that the worker writes next: the latest copied snapshot with the identity line and the tools that the request of the helper's response sent, read from that request's `api-request` and `api-request-shape` records. Like Claude Code, it records the tools that have an input schema and are not deferred, in the order sent. It leaves out the fields that record the request's message format (`systemTurns`, `toolChangeHeader`, `inlineTools`, `keptReminders`), so the child's request decides them as the worker's first request did. When the copied snapshot already holds that identity line and those tools, nothing is appended. A child of a fork of the main conversation reads the main conversation's snapshot through its `fork-context-ref`.

With tool search on, a request declares the recorded tools that the agent's tool pool holds, in the recorded order, and defers the pool's other tools, except the ones Claude Code never defers, such as ToolSearch and, while forks are enabled, the Agent tool. Without tool search, it declares the whole pool.

The snapshot does not record the model. A resumed fork runs on the model of the agent that resumes it (`model: inherit`), and its tool pool is that agent's tools. A resumed agent of another type runs on the model in its metadata, and its tool pool is its agent definition applied to the tools that the resumer's permissions and MCP connections allow. The helper therefore writes the source's agent type into the child's metadata. A child of a fork is a built-in fork with `model: inherit`. A child of a general-purpose, specialized or workflow worker takes the source's `agentType`, `isBuiltIn`, `model`, `pickedEffortModel`, `effort`, `requestShape` and `requestNonInteractive`. With `--fork-another-model`, the requested model replaces the source's and `pickedEffortModel` is left out; a child of a fork on another model is a general-purpose agent. Claude Code writes an agent type into every agent's metadata, and the helper refuses a source whose metadata it cannot read or that does not name an agent type.

The child's `spawnDepth` is one more than the source's. Claude Code records `spawnDepth` for the agents that the Agent tool starts, but not for a skill or slash command that runs as a forked agent in the foreground or for an observer. It starts a forked skill one level deeper than whatever ran it: the agent that the metadata names in `parentAgentId`, or the main conversation, at depth 0, when `parentAgentId` is absent. The helper counts a source without a recorded depth the same way.

In live runs on 2.1.323 with a Haiku main conversation, a child given the fork type in place of its general-purpose Haiku worker's type and started by the main conversation read none of the worker's 28,575-token prefix from the cache without the appended snapshot, because its request sent the main conversation's tools and identity line; with the snapshot, such a child read all of a 28,587-token prefix. With a Sonnet worker, such a child ran on Haiku and read 5,861 tokens of a 30,434-token prefix, and a child with the worker's agent type ran on Sonnet and read all of a 30,440-token prefix.

### Starting a child so that it reads the cache

Start the child with `SendMessage` from the source worker or from the main conversation. The directive is appended after the copied history, so its text does not change the prefix. The child reads the source's prefix when:

- it starts while the source's cache entries live: five minutes after the source's last request, or one hour where Claude Code requests the one-hour cache for that agent type, which the source's assistant records name in `promptCacheRequested`;
- for a child of a fork, the resumer runs on the source's model: the source itself, or the conversation the source was forked from, without a model switch since then;
- the child's tool pool holds the recorded tools, and every tool in it that Claude Code never defers is among them. A general-purpose agent has the Agent tool only below the subagent spawn depth limit (3 unless `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` sets another value), and a resumed agent's tools are chosen at the resumer's depth; when the source is at that limit and forks are enabled, start the child from the source.

To check, compare the child's first assistant record with the source's request that made the helper call: the child's `cache_read_input_tokens` should equal that request's `cache_read_input_tokens` plus `cache_creation_input_tokens`.

Thinking blocks in the copied history can still cut the read short, and the helper cannot prevent it. The API can drop thinking blocks of the copied history from the child's request; it reports each drop in its response as `thinking_dropped` with reason `prefix_binding_mismatch`, and Claude Code writes a `thinking_drop` attachment before the next assistant record. In live runs on 2.1.323 with Haiku, the API kept the thinking block of the response that called the helper in every run, and it dropped thinking blocks of earlier responses in three runs: two of those children read only 17,309 of 30,639 and 17,728 of 91,132 tokens, and the third, whose only dropped block was the source's last earlier one, read 92,236 tokens. Claude Code's own forks and agents get such drops too: on 2.1.323, a fork's request with 68 of its 180 thinking blocks dropped read 18,516 tokens from the cache and wrote 719,394.

## Model selection

The default for a child of the main conversation or of a fork is a built-in fork with `model: inherit`; a child of a worker of another type keeps that worker's model, as described in "The child's agent type":

```bash
SUPER_SUBAGENT_INVOCATION_ID=REPLACE_WITH_FRESH_32_HEX_DIGITS \
  python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py prepare \
  "Review the proxy retirement tests"
```

For a non-Claude model, use the fresh-worker command above: `prepare --fresh --model gpt-6.1-sol`. The regular `Agent` tool accepts only Claude model choices; this helper stores the requested provider model ID in regular-agent metadata.

Claude Code forces built-in forks to `model: inherit`. Keep forks on their parent's model. Fresh preparation starts without an inherited prompt prefix, so changing providers does not resend the parent's conversation. Use `SendMessage` to continue an existing worker on its selected model.

Optional creation controls:

```text
--name NAME          replace the generated readable name
--agent-id ID        use a predetermined agent ID
--spawn-depth N      override depth; fresh workers and main forks default to 1; worker forks use parent depth plus 1
```

## Resume workflow agents

Workflow agents are stored under:

```text
<session>/subagents/workflows/wf_.../
```

Expose every agent from a workflow to `SendMessage`:

```bash
python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py \
  link-workflow wf_01234567-abc
```

Select individual agents by repeating `--agent-id`:

```bash
python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py \
  link-workflow wf_01234567-abc \
  --agent-id a1111111111111111 \
  --agent-id a2222222222222222
```

The workflow directory must be a direct child of the selected session's `subagents/workflows/` directory. Foreign-session paths are rejected because their `fork-context-ref` records name another main transcript. Each filename must contain a Claude Code recipient ID: `a` plus 16 lowercase hexadecimal digits, optionally preceded by a 1-63 character ASCII name and `-`.

Before publication, the helper parses the selected metadata and transcript. It requires at least one `isSidechain: true` record with the exact filename agent ID, a UUID, and a parseable timestamp. The newest such record must have a complete local `parentUuid` chain because Claude Code uses it as the resume leaf. A completed assistant record and `fork-context-ref` are not required. When a fork reference is present, the helper still verifies that it names this agent and the selected parent session.

By default, the top-level JSONL and metadata are relative symlinks. Existing matching links are accepted. Any different file or link stops the operation before publication.

Override the resumed model without changing the workflow's stored metadata:

```bash
python3 /home/juraj/claude-skills/super-subagent/scripts/super_subagent.py \
  link-workflow wf_01234567-abc \
  --agent-id a1111111111111111 \
  --model gpt-5.6-sol
```

When the source metadata has `isFork: true`, the top-level metadata copy removes `isFork`, uses `agentType: general-purpose`, and stores the selected model so Claude Code preserves it on later resumes. If publication fails partway through several agents, the helper removes every destination created by that invocation and leaves preexisting matching links unchanged.

Continue a linked agent with:

```text
SendMessage({to: "<agent_id>", message: "Continue from your transcript. <directive>"})
```

## Verification

```bash
python3 -m unittest discover \
  -s /home/juraj/claude-skills/super-subagent/tests \
  -v
```
