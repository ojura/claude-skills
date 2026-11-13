---
name: reingest-transcript
description: Render the main conversation or one worker's own records from a Claude Code JSONL transcript, by compaction interval and topic, and read back what the context lacks; pseudocompact a running session with /pseudocompact, or a stopped session or subagent with the pseudocompact.py CLI. Use after a compaction, to shrink or light-resume a stale or full subagent before resuming it with SendMessage, or to understand what /pseudocompact did.
---

# Reingest transcript

`extract.py` renders the conversation in a transcript, cut into compaction intervals, and reports what each interval is and where it is in the output. The `pseudocompact` plugin in this folder adds `/pseudocompact`, which replaces the live context with such a rendering through the engine's own compaction, and its `pseudocompact.py` writes the same pseudocompaction into the transcript of a session or subagent that is not running.

## When to use
- After a compaction, when you need exact earlier content such as strings, code, decisions, or the order of actions.
- To shrink a stale or full subagent, or light-resume a stale fork, before resuming it with SendMessage under the same agent id (see Pseudocompacting a subagent).
- The compaction note "read the full transcript at: `<path>.jsonl`" names a main-session file. Worker transcripts are under `<session-id>/subagents/agent-<id>.jsonl`.

## Rendering a transcript
```
# What the live context lacks, read back by the conversation itself
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <SESSION.jsonl | session id> /tmp/turns.jsonl

# One worker's own records, for its successor
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <agent-ID.jsonl> /tmp/sidechain.jsonl --scope sidechain
```
- `--scope main` (default) renders the main conversation and leaves out the workers' records. `--scope sidechain` renders one worker's own `isSidechain` records; for a fork it leaves out the conversation the fork inherited and reports where that inherited part ends (the `fork-context-ref`). `--agent-id ID` picks the worker when a file has several.
- `--topics` says what to render, comma-separated, or `all`. The default is `user,assistant,tool-call-descr`.
  - `user`: the user role's text: typed prompts, other agents' messages, task notifications, text the harness adds (shortened, see `--meta`), interrupt markers, local slash commands and their output.
  - `assistant`: the model's text.
  - `thinking`: the model's thinking, where the transcript kept its text.
  - `tool-calls`: each call's name, id and input, string values cut to `--cap` characters (default 300; 0 keeps them whole).
  - `tool-call-descr`: each call's name and its `description` input. Bash, Agent and Monitor calls nearly always have one; for a tool without one (Read, Edit, Write, SendMessage, Skill and others) it is the call's arguments on one line, string arguments first, cut to 80 characters.
  - `tool-results`: each call's result, cut to `--cap` characters.
  When both `tool-calls` and `tool-call-descr` are given, `tool-calls` applies, since the full input includes the description.
- `--intervals` says which intervals to render: `missing`, `live`, `all`, and numbers or ranges such as `3` or `2-4`, 1 being the oldest. The default is `missing` for `--scope main` and `missing,live` for `--scope sidechain`, whose reader is a successor that has none of the worker's intervals in its context. See Intervals below.
- `--last N` keeps only the newest N of the selected intervals, rendered or contained in a pseudocompaction; `--budget TOKENS` keeps the newest that fit in that many tokens (four bytes to a token).
- `--meta stub|drop|keep` (default `stub`): text the harness adds as a user message, an `isMeta` user record without a sender (a skill's contents, a session-name reminder), is shortened to its first line. A single skill load can be ~8,500 lines; `keep` keeps it whole when that text is itself what you need.
- `--format jsonl` (default) or `--format md`, the same records as prose under banners, for reading by eye.

Read the gaps first if the report lists any, then the INTERVALS table, then the lines it points to. Each rendered interval's line range comes with its size in tokens; the `Read` tool reads at most about 25k tokens per call, so read a large interval in pages with `offset` and `limit`.

## Output records
One JSON record per line:

```json
{"r":"head","scope":"main","topics":["user","assistant","tool-call-descr"],"intervals":[3,4],"of":5,"src":"..."}
{"r":"interval","k":3,"start":"<uuid>","opened":"compaction (auto)","from":"...","to":"..."}
{"i":1,"r":"summary","t":"This session is being continued ..."}
{"i":2,"r":"user","t":"..."}
{"i":3,"r":"asst","t":"..."}
{"i":4,"r":"calls","x":[{"n":"Bash","d":"List the skills repo"},{"n":"Read","d":"file_path=/home/juraj/x.py limit=40"}]}
{"i":5,"r":"team","queued":true,"msgs":[{"from":"navines-lead","addr":"uds:/run/user/1000/cc-socks/42.sock","mode":"bypass","t":"..."}]}
```

`r` says what a record is: **user** (typed by the user), **team** (a message from another agent: a teammate, a subagent, another session, the coordinator that started a fork, or the parent's directive in a fork's first message), **task** (a task notification), **meta** (text the harness adds), **sys** (interrupt markers, local slash commands and their output, other text the harness adds), **asst** (the model's text), **think** (its thinking), **calls** (a run of tool calls; `n` the tool, `d` its description, `in` and `id` its input, `out` and `err` its result, as the topics ask), **summary** (a compaction's summary), **interval** (where an interval starts; `"resumed": true` where its own records go on after records copied from a pseudocompaction), **copied** (where the records copied from a pseudocompaction summary start), **break** (where a message's recorded parent link could not be followed, and what the rendering did instead). `queued: true` marks a message that arrived while a turn was running. Agent messages and task notifications are parsed into fields, and the boilerplate the harness repeats around them is dropped; a team record keeps any other text around them. In a team message, `from` is the sender's name, a teammate's message can add its `summary`, a message from another session adds `addr` (the address a reply goes to) and `mode` (the sender's permission mode), and `agent` is the sender's task id when it differs from `from`.

The head record names the scope, the topics and the rendered intervals. In sidechain mode it also names the worker and its `fork-context-ref`: `parentLastUuid`, and, found in the parent's transcript, `at` (that record's time) and `after` (its text or tool calls, cut to 100 characters).

## Intervals
The conversation is cut at its compactions: interval 1 runs from the first message to the first compaction, the live interval from the last compaction to the newest message. `opened` says what started each one: `session start`, `compaction (auto)` or `compaction (manual)` (the engine's summarizer; a `/pseudocompact` compaction is recorded with trigger `manual` too), `pseudocompaction`, or `pseudocompaction --truncate`. A fork's pseudocompaction, which has no boundary, opens its interval at the summary itself.

A summary that `/pseudocompact` wrote contains the intervals it rendered, and its head record lists them in `holds`, by the uuid each interval starts at. A rendering that includes an interval opened by such a summary copies the summary's records, under their own interval markers, instead of rendering those intervals again from the transcript. `missing` therefore adds, newest first, every interval that is not covered yet: the live interval is covered when the reader has it in context, a rendered interval is covered, and so is every interval contained in the pseudocompaction that opens a covered one. After a series of pseudocompactions the live interval alone covers everything, since each summary also lists what it copied.

An interval that a summary contains and that is also rendered from the transcript (say with `--intervals all`) is shown once, from the transcript. The summaries that the engine's summarizer and `--truncate` write do not contain earlier intervals, so the intervals before them count as missing; after a truncation, the next default `/pseudocompact` brings them back.

A reingest-transcript run in the conversation (this skill used by hand) does not count as containing anything. Its content arrives in tool results, which the default topics leave out, and its reads are whatever the model chose, often a `sed` range or a `grep` (in a sample of 1,500 transcripts, 421 of the 620 reads of a rendering were Bash commands), so the transcript does not show which intervals it brought back whole. The intervals it read are rendered again from the transcript.

## /pseudocompact
`/pseudocompact` replaces the context with a rendering of the transcript, made by `pseudocompact/pseudocompact.py`, and the session keeps running: the engine writes a `compact_boundary` whose `logicalParentUuid` names the last message before it, so the parent links still lead from the summary back through the whole history. The summary is one user message. Its first line starts with `[pseudocompact] ` and says what it contains, and the transcript view shows only that line and the number of records after it; the model reads all of it.

```
/pseudocompact [--help] [--dry-run] [--truncate] [--agent ID [--keep-fork-point]] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep]
```
- `--help` (also `-h` or `help`) lists the options, with one line on each.
- `--agent ID` writes the pseudocompaction into that subagent's transcript instead, for its next resume (see Pseudocompacting a subagent).
- With no options it renders `missing,live`: the live interval, which the compaction takes out of the context, and every interval that an earlier pseudocompaction does not contain. It keeps the newest of them that fit in half of the room the context has, so the conversation has the other half to go on in. The room is the auto-compaction threshold (the window when auto-compaction is off) less what stays when the messages go: the system prompt, tools, memory files and the rest. Each interval is measured as it renders under the chosen topics, so `--topics user` fits more of them. The live interval stays whatever its size.
- `--last N` keeps the newest N intervals instead, and an explicit `--intervals` keeps what it names; a rendering larger than the whole room is then refused, and the answer names the `--last` that fits.
- `--truncate` replaces the context with a short notice.
- `--dry-run` shows what the context would hold, with the INTERVALS table, and changes nothing.

A dry run and a refusal answer at once, starting with the outcome ("Dry run, nothing changed", "Not pseudocompacted"), then the facts as aligned fields and any gaps in the rendering. Otherwise the command answers that the rendering is ready, and the compaction starts from a timer once that answer is in, since the engine compacts only between turns and a command holds the turn while it runs. A notice row then says how the compaction went; after a pseudocompaction it starts with "Pseudocompacted" and lists the same fields.

### The two plugins
A plugin's hooks never answer an event that its own code raised, so the plugin that starts the compaction cannot answer it. `pseudocompact` registers the command and starts the compaction with the summary as its instructions; `pseudocompact-compaction` answers any main-conversation compaction whose instructions are such a summary, with the summary as the whole conversation, and the summarizer does not run. It also adds `$.pseudocompactCompaction`, which `/pseudocompact` calls to check that it is loaded before it compacts; without it the summarizer would take the summary for instructions. Both are folders of this skill and load as skills-folder plugins through their own links:

```
ln -s ~/claude-skills/reingest-transcript/pseudocompact ~/.claude/skills/pseudocompact
ln -s ~/claude-skills/reingest-transcript/pseudocompact-compaction ~/.claude/skills/pseudocompact-compaction
```

A session started before the links were made loads them after `/reload-plugins`.

## Framing in a worker's transcript
A worker's transcript keeps the framing that the harness and super-subagent put around messages; the rendering keeps the words and drops the framing:
- "The user sent a new message while you were working:" and its closing paragraph: a `user` record, `queued`.
- "The coordinator sent a message while you were working:" and "Address this before completing your current task.": a `team` record from `coordinator`, `queued`.
- `<fork-boilerplate>`: a one-line `meta` record; a directive after it in the same message ("Your directive: ...") is a `team` record from `parent`. super-subagent's seed ("Your directive is the following user message.") is the `meta` record alone.
- super-subagent's child bootstrap ("You are the child created by the parent's completed execution of the super-subagent workflow.", with its line breaks, alone or after the fork boilerplate of a child whose source had no `fork-context-ref`): a one-line `meta` record saying that the records above it are the history the child was copied from.
- A task notification's "[SYSTEM NOTIFICATION - NOT USER INPUT]" preamble: dropped; the notification is a `task` record.

## Pseudocompacting a transcript that is not running
```
python3 -P -B ~/.claude/skills/pseudocompact/pseudocompact.py <session id | SESSION.jsonl> --write [--agent ID] [--keep-fork-point] [--truncate] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep] [--budget TOKENS] [--dry-run] [--json]
```
`--write` appends the pseudocompaction that `/pseudocompact` would make to the transcript itself, for a session or subagent that is not running. A main session is resumed with `claude --resume <id>` afterwards; a subagent, named with `--agent ID` (its file is `<session>/subagents/agent-<ID>.jsonl`, or in a workflow's folder under it), is resumed by the next `SendMessage` to it, with the same agent id. The options and the defaults are `/pseudocompact`'s. Without `--budget`, the room is the largest context the transcript's own records show: an auto-compaction's `preTokens`, or else the largest request one of its responses reports. Only records are appended, so the report's `truncate -s <bytes> <file>` line undoes the write.

What it appends is what the engine reads on a resume:
- A main session: a `compact_boundary` whose `logicalParentUuid` names the newest message, the summary as a user message under it, and a `last-prompt` naming the summary, since a resume starts from the message that the file's last `last-prompt` names.
- A general-purpose worker: the same boundary and summary, with its `isSidechain` and `agentId`. A resume starts from the agent's newest record that is not the parent of another of its records, and follows `parentUuid` back to the boundary.
- A fork: the summary as a user message with a null `parentUuid` and a `logicalParentUuid` naming the newest message, and no boundary. On a resume the engine puts the parent's conversation, up to the `fork-context-ref`'s `parentLastUuid`, in front of the agent's records, and then cuts the request at its last `compact_boundary`, so a boundary would leave the fork without its inherited conversation. Unless `--keep-fork-point`, a new `fork-context-ref` also makes the fork's inherited conversation run to its parent's newest message: the newest user or assistant record, or, while the parent's newest response waits on a tool call (as when the parent runs this command), the newest one before that response. A resume uses the last `fork-context-ref` in the file.

It refuses a main session that a running process holds (its `~/.claude/sessions/<pid>.json`), and a subagent whose last tool call does not have a result yet, if its transcript changed within the last ten minutes, the longest a foreground tool call runs. It cannot tell an in-process agent that waits for messages, such as a teammate, from a stopped one: run it on a subagent that has stopped.

## Pseudocompacting a subagent
A parent shrinks a stale or full subagent, or light-resumes a stale fork, in two steps: `pseudocompact.py <session> --write --agent <id>`, then `SendMessage` to `<id>`. `/pseudocompact --agent <id>` does the first step from the main prompt. The subagent keeps its id, so its teammates and the coordinator reach it under the same name.

For a fork this is the light resume: the resumed request reads the parent's conversation as it is now from the prompt cache, which the parent's own requests keep warm, and adds only the rendering of the fork's own records. In a test, a resumed fork's request read 55,012 tokens from the cache and wrote 870, and it included the parent's turns made after the fork. A general-purpose worker resumes on its own system prompt and the rendering. For a fork whose inherited conversation was moved, the summary's first line says where the parent's conversation now ends and where the fork had forked.

## How the conversation is followed
For `--scope main`, the script starts at the newest message outside the workers' sidechains and follows each message's parent link back to the first message; abandoned retries and the workers' records are left out. For `--scope sidechain`, it selects one `agentId`, follows only that worker's `isSidechain` records, and stops at the worker's first message. Both follow `logicalParentUuid` where a record has one and `parentUuid` otherwise, which leads through compaction boundaries; subagents can compact on their own, and the sidechain scope follows their boundaries the same way. `<system-reminder>` blocks are removed.

A message that arrives while a turn is running is not written as a user message. The harness writes it as an `attachment` record of type `queued_command`, with the text in `attachment.prompt` and the sender in `attachment.origin`, and shows it to the model inside a system-reminder. That attachment is the only record of the message, so the script treats it as a turn, and when it is the newest record, such as the user's last word to a worker that then died, the rendering ends with it.

**A parent that was never written.** A killed process leaves a `last-prompt` naming a message it never wrote, and the next start makes that missing uuid the parent of its first message. The script then goes on from the newest message written before it. That link is inferred, not recorded: the rendering gets a `{"r":"break"}` record at that point, the report lists it among the gaps, and the messages on either side may not have followed each other.

**A compaction whose parent links loop.** A compaction keeps the last few messages before it verbatim (`compactMetadata.preservedMessages`). It can write them under its new summary while its boundary's `logicalParentUuid` names the last of them, so the links lead from the boundary through the kept messages and the summary back to the boundary. The script repairs that one layout the way step P in `~/claude-patches` does (`src/d1e.js`; the rule is in its `docs/invariant.md`): it links the kept messages in their recorded order, links the first of them to the nearest record of the same conversation written before the boundary, renders the compaction's summary there and opens an interval at it. The report lists each repair with that record, and says whether the first kept message names it as its parent or it was chosen by its position in the file. A placement by position is not a gap: the kept messages are the last messages before the compaction, so they follow the last record written before it apart from them. Any other loop stops the rendering, with a break record and a line among the gaps.

The report on stdout:
- **Gaps in the rendering**, printed only when the rendering lacks part of the conversation: each message whose parent was never written, each loop that stopped the rendering, and each compaction in the file that the parent links do not reach. A compaction listed there is not in any interval, so the file has more history than the table describes.
- **Repaired compactions**, printed when the rendering crossed a compaction whose parent links loop: for each, how many kept messages it has and which record they follow.
- **INTERVALS**, one line per interval: what opened it, its times, the size of its own rendering, and whether it is rendered (with its line range and size), contained in the pseudocompaction that opened a later interval, live, or left out.

## Gotchas
- **Read the gaps before trusting the table.** If the report lists any, the intervals describe less than the whole file.
- **A line is a whole message, so the line count does not predict the read size.** Use the sizes in the table.
- **Sidechain mode does not compare workers.** Render the predecessor's and the replacement's transcripts separately, then compare decisions, file paths, hashes, unfinished checks, rejected approaches, and pending messages.
- A `fork-context-ref` has no UUID and no `parentUuid`. It is reported as the point where the inherited conversation ends, and the parent links do not pass through it.
- The live JSONL keeps growing, so counts change between runs.
- **Each sender is marked in a different field, and a teammate in none.** Text you typed has `origin.kind = "human"` and stays yours when it quotes an agent's message block. A task notification has `origin.kind = "task-notification"`; an older queued one has only `commandMode: "task-notification"`. A message from a subagent or teammate of this session, or from another session, has `origin.kind = "peer"` and `isMeta: true`, with its words in an `<agent-message from=...>` block (this session's agents) or a `<cross-session-message from=... from-name=... from-mode=...>` block (another session). A fork's coordinator has `origin.kind = "coordinator"` and no block. A `<teammate-message>` record has neither `origin` nor `isMeta` and is otherwise identical to typed text, so the block is the only thing that identifies it. The renderer parses blocks only where a sender can have written them, never in a compaction summary or in text the harness added, since those quote them.
- **A message delivered mid-turn exists only as a `queued_command` attachment.** Searching the user records for something the user or a peer said while a worker was busy does not find it; search the attachments, or read the rendering, where the record says `queued`.
- Don't count "user turns" by role alone: one record can have a `tool_result` and a `text` block together, and `[Request interrupted by user]` and slash-command records are user-role records too. The `r` field tells them apart.
- In a teleported session the tool names change partway (`bash_tool` to `Bash`, `view` to `Read`, `str_replace` to `Edit`, `create_file` to `Write`), at the point where the session changed machines.

## Tests
```
python3 -P -B -m pytest -q -p no:cacheprovider ~/claude-skills/reingest-transcript/tests
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact-compaction
```
