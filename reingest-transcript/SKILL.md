---
name: reingest-transcript
description: Render the active main conversation or one worker's local sidechain from a Claude Code JSONL transcript, by compaction interval and topic, and read back what the context lacks; pseudocompact a running session with /pseudocompact, or a stopped session or subagent with the pseudocompact.py CLI. Use after a compaction, to shrink or light-resume a stale or full subagent before resuming it with SendMessage, or to understand what /pseudocompact did.
---

# Reingest transcript

`extract.py` renders a transcript's active conversation, cut into compaction intervals, and reports what each interval is and where it sits in the output. The `pseudocompact` plugin in this folder adds `/pseudocompact`, which replaces the live context with such a rendering through the engine's own compaction, and its `pseudocompact.py` writes the same pseudocompaction into the transcript of a session or subagent that is not running.

## When to use
- After a compaction, when you need exact prior content such as strings, code, decisions, or action order.
- To shrink a stale or full subagent, or light-resume a stale fork, before resuming it with SendMessage under the same agent id (see Pseudocompacting a subagent).
- The compaction note "read the full transcript at: `<path>.jsonl`" points straight at a main-session file. Worker transcripts live under `<session-id>/subagents/agent-<id>.jsonl`.

## Rendering a transcript
```
# What the live context lacks, read back by the conversation itself
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <SESSION.jsonl | session id> /tmp/turns.jsonl

# One worker's own records, for its successor
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <agent-ID.jsonl> /tmp/sidechain.jsonl --scope sidechain
```
- `--scope main` (default) walks the active lead path and leaves out worker records. `--scope sidechain` walks one worker's local `isSidechain` path, reports its `fork-context-ref` as the boundary and leaves out the inherited parent history. `--agent-id ID` picks the worker when a file holds several.
- `--topics` says what to render, comma-separated, or `all`. The default is `user,assistant,tool-call-descr`.
  - `user`: what the user role carried: typed prompts, other agents' messages, task notifications, harness injections (stubbed, see `--meta`), interrupt markers, local slash commands and their output.
  - `assistant`: the model's text.
  - `thinking`: the model's thinking, where the transcript kept its text.
  - `tool-calls`: each call's name, id and input, string values clipped to `--cap` (default 300 characters; 0 keeps them whole).
  - `tool-call-descr`: each call's name and its `description` input. Bash, Agent and Monitor calls nearly always have one; for a tool without one (Read, Edit, Write, SendMessage, Skill and others) it is the call's arguments on one line, string arguments first, cut to 80 characters.
  - `tool-results`: each call's result, clipped to `--cap`.
  `tool-calls` takes the place of `tool-call-descr` when both are given, since the full input holds the description.
- `--intervals` says which intervals to render: `missing`, `live`, `all`, and numbers or ranges such as `3` or `2-4`, 1 being the oldest. The default is `missing` for `--scope main` and `missing,live` for `--scope sidechain`, whose reader is a successor that holds none of the worker's intervals. See Intervals below.
- `--last N` keeps only the newest N of the selected intervals, rendered or carried; `--budget TOKENS` keeps the newest that fit in that many tokens (four bytes to a token).
- `--meta stub|drop|keep` (default `stub`): harness injections, `isMeta` user nodes that no sender's origin claims (skill dumps, session-name reminders), are stubbed to one line. A single skill load can be ~8,500 lines; `keep` emits it when the injected content is itself what you need.
- `--format jsonl` (default) or `--format md`, banner-delimited prose for reading by eye.

Read the COVERAGE block if it printed, then the INTERVALS table, then the lines it points at. Each rendered interval's line range comes with its size in tokens; the `Read` tool caps ~25k tokens per call, so page a large interval with `offset` and `limit`.

## Output shape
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

`r` says what a record is: **user** (the operator typed it), **team** (a message from another agent: a teammate, a subagent, another session, the coordinator that started a fork, or the parent's directive in a fork's first message), **task** (a task notification), **meta** (a harness injection), **sys** (interrupt markers, local slash commands and their output, other harness text), **asst** (the model's text), **think** (its thinking), **calls** (a run of tool calls; `n` the tool, `d` its description, `in` and `id` its input, `out` and `err` its result, as the topics ask), **summary** (a compaction's summary), **interval** (where an interval starts; `"resumed": true` where its own records continue after a carried block), **carried** (where a pseudocompaction summary's records start), **break** (where the walk left the recorded chain). `queued: true` marks a message that arrived while a turn was running. Agent messages and task notifications are parsed into fields, and their repeated harness boilerplate is dropped; a team record keeps any surrounding prose that is not that boilerplate. In a team message, `from` is the sender's name, a teammate's message can add its `summary`, a message from another session adds `addr` (the address a reply goes to) and `mode` (the sender's permission mode), and `agent` is the sender's task id when it differs from `from`.

The head record names the scope, the topics and the rendered intervals. In sidechain mode it also names the worker and the `fork-context-ref` boundary: `parentLastUuid`, and, found in the parent's transcript, `at` (that record's time) and `after` (its text or tool calls, cut to 100 characters).

## Intervals
The walk cuts the conversation at its compaction boundaries: interval 1 runs from the root to the first boundary, the live interval from the last boundary to the newest entry. `opened` says what began each one: `session start`, `compaction (auto)` or `compaction (manual)` (the engine's summarizer; a `/pseudocompact` compaction is recorded with trigger `manual` too), `pseudocompaction`, or `pseudocompaction --truncate`. A fork's pseudocompaction, which has no boundary, opens its interval at the summary itself.

A summary that `/pseudocompact` wrote holds the intervals it rendered, and its head record lists them by the uuid each interval starts at. A rendering that includes an interval opened by such a summary carries the summary's records along, under their own interval markers, instead of rendering those intervals again from the transcript. `missing` therefore adds, newest first, every interval that nothing held yet holds: not the live interval when the reader holds it, not a rendered interval, and not an interval that a carried summary holds. After a row of pseudocompactions the live interval alone covers everything, since each summary lists what it carried itself.

An interval that a summary holds and that is also rendered from the transcript (say with `--intervals all`) is shown once, from the transcript. The engine's summarizer and `--truncate` hold nothing, so the intervals before them count as missing; after a truncation, the next default `/pseudocompact` brings them back.

A reingest-transcript run in the conversation (this skill used by hand) does not count as holding anything. Its content arrives in tool results, which the default topics leave out, and its reads are whatever the model chose, often a `sed` range or a `grep` (421 of the 620 reads in the last 1,500 transcripts were Bash commands on the rendering), so the transcript does not show which intervals it brought back whole. The intervals it re-read are rendered again from the transcript.

## /pseudocompact
`/pseudocompact` replaces the context with a rendering of the transcript, made by `pseudocompact/pseudocompact.py`, and keeps the session running: the engine writes a `compact_boundary` whose `logicalParentUuid` names the last message before it, so the whole history stays walkable behind the summary. The summary is one user message. Its first line starts with `[pseudocompact] ` and says what it holds, and the transcript view shows only that line and the number of records after it; the model reads all of it.

```
/pseudocompact [--agent ID [--keep-fork-point]] [--truncate] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep] [--dry-run]
```
- `--agent ID` writes the pseudocompaction into that subagent's transcript instead, for its next resume (see Pseudocompacting a subagent).
- With no options it renders `missing,live`: the live interval, which the compaction takes out of the context, and every interval no carried summary holds. It keeps the newest of them that fit in half of the room the context has, so the conversation has the other half to go on in. The room is the auto-compaction threshold (the window when auto-compaction is off) less what stays when the messages go: the system prompt, tools, memory files and the rest. Each interval is measured as it renders under the chosen topics, so `--topics user` fits more of them. The live interval stays whatever its size.
- `--last N` keeps the newest N intervals instead, and an explicit `--intervals` keeps what it names; a rendering larger than the whole room is then refused, and the report names the `--last` that fits.
- `--truncate` replaces the context with a notice alone.
- `--dry-run` prints the INTERVALS table and what the context would hold.

After rendering, the command answers, and the compaction starts from a timer once the answer is in: the engine compacts only between turns, and a command holds the turn while it runs. A notice row says how the compaction went.

### The two plugins
A plugin's hooks never answer an event its own code raised, so the plugin that starts the compaction cannot answer it. `pseudocompact` registers the command and starts the compaction with the summary as its instructions; `pseudocompact-compaction` answers any main-conversation compaction whose instructions are such a summary, with the summary as the whole conversation and no summarizer run. It also adds `$.pseudocompactCompaction`, which `/pseudocompact` calls to check it is loaded before it compacts; without it the summarizer would take the summary for instructions. Both are folders of this skill and load as skills-folder plugins through their own links:

```
ln -s ~/claude-skills/reingest-transcript/pseudocompact ~/.claude/skills/pseudocompact
ln -s ~/claude-skills/reingest-transcript/pseudocompact-compaction ~/.claude/skills/pseudocompact-compaction
```

A session started before the links were made loads them after `/reload-plugins`.

## Framing in a worker's transcript
A worker's transcript keeps the framing the harness and super-subagent put around messages; the rendering keeps the words and drops the framing:
- "The user sent a new message while you were working:" and its closing paragraph: a `user` record, `queued`.
- "The coordinator sent a message while you were working:" and "Address this before completing your current task.": a `team` record from `coordinator`, `queued`.
- `<fork-boilerplate>`: a one-line `meta` stub; a directive after it in the same message ("Your directive: ...") is a `team` record from `parent`. super-subagent's seed ("Your directive is the following user message.") is the stub alone.
- super-subagent's child bootstrap ("You are the child created by the parent's completed execution of the super-subagent workflow.", with its line breaks, alone or after the fork boilerplate of a child whose source had no `fork-context-ref`): a `meta` stub saying that the records above it are the child's inherited reference.
- A task notification's "[SYSTEM NOTIFICATION - NOT USER INPUT]" preamble: dropped; the notification is a `task` record.

## Pseudocompacting a transcript that is not running
```
python3 -P -B ~/.claude/skills/pseudocompact/pseudocompact.py <session id | SESSION.jsonl> --write [--agent ID] [--keep-fork-point] [--truncate] [--topics LIST] [--intervals LIST] [--last N] [--budget TOKENS] [--dry-run] [--json]
```
`--write` appends the pseudocompaction that `/pseudocompact` would make to the transcript itself, for a session or subagent whose context nothing holds in memory. A main session is resumed with `claude --resume <id>` afterwards; a subagent, named with `--agent ID` (its file is `<session>/subagents/agent-<ID>.jsonl`, or under a workflow folder), is resumed by the next `SendMessage` to it, with the same agent id. The options and the defaults are `/pseudocompact`'s. Without `--budget`, the room is the largest context the transcript's own records show: an auto-compaction's `preTokens`, or else the largest request one of its responses reports. Only records are appended, so the report's `truncate -s <bytes> <file>` line undoes the write.

What it appends is what the engine reads on a resume:
- A main session: a `compact_boundary` whose `logicalParentUuid` names the leaf, the summary as a user message under it, and a `last-prompt` naming the summary, from which a resume takes its leaf.
- A general-purpose worker: the same boundary and summary, with its `isSidechain` and `agentId`. A resume starts from the newest of the agent's records that none of them names as parent, and walks `parentUuid` back to the boundary.
- A fork: the summary as a user message with a null `parentUuid` and a `logicalParentUuid` naming the leaf, and no boundary. On a resume the engine puts the parent's prefix from the fork's `fork-context-ref` in front of the agent's records and then cuts the request at its last `compact_boundary`, so a boundary would leave the fork without its inherited history. Unless `--keep-fork-point`, a new `fork-context-ref` also points the fork at its parent's current tip: the newest user or assistant record, or, while the parent's newest response waits on a tool call (as when the parent runs this command), the newest one before that response. The last `fork-context-ref` of a file is the one a resume uses.

It refuses a main session that a running process holds (its `~/.claude/sessions/<pid>.json`), and a subagent whose last tool call has no result while its transcript changed within the last ten minutes, the longest a foreground tool call runs. It cannot tell an in-process agent that waits for messages, such as a teammate, from a stopped one: run it on a subagent that has stopped.

## Pseudocompacting a subagent
A parent shrinks a stale or full subagent, or light-resumes a stale fork, in two steps: `pseudocompact.py <session> --write --agent <id>`, then `SendMessage` to `<id>`. `/pseudocompact --agent <id>` does the first step from the main prompt. The subagent keeps its id, so its teammates and the coordinator need no new name.

For a fork this is the light resume: the resumed request reads the parent's current prefix from the prompt cache, which the parent's own requests keep warm, and adds only the rendering of the fork's own records. In a test of 2026-11-13, a resumed fork's request read 55,012 tokens from the cache and wrote 870, and it held the parent's turns made after it forked. A general-purpose worker resumes on its own system prompt and the rendering. The summary's first line says, for a retargeted fork, where its parent's conversation now ends and where the fork had forked.

## What the walk does
For `--scope main`, the walk goes from the most recent non-sidechain entry towards the root along the active lead path; abandoned retries and worker sidechains are left out. For `--scope sidechain`, it selects one `agentId`, walks only that worker's `isSidechain` records and stops at the local root. Both prefer `logicalParentUuid` over `parentUuid`, which carries the walk through compaction boundaries; subagents can compact independently of the lead, and the sidechain walk follows those boundaries the same way. `<system-reminder>` blocks are stripped.

A message that arrives while a turn is running is not written as a user message. The harness writes it as an `attachment` record of type `queued_command`, with the text in `attachment.prompt` and the sender in `attachment.origin`, and shows it to the model inside a system-reminder. That attachment is the only record of the message, so the walk treats it as a turn, and when it is the newest record, such as the operator's last word to a worker that then died, it is the leaf.

**The walk does not always reach the root.** A killed process leaves a `last-prompt` naming an entry it never wrote, and the next boot parents its first entry onto that missing uuid. The walk then rejoins the newest conversation entry before the break and keeps going. That join is inferred, not recorded: it gets a `{"r":"break"}` record at the spot and a COVERAGE line, and the records either side of it may not be consecutive.

**A compaction can point its boundary into a cycle.** The boundary's `logicalParentUuid` names the tail of the compaction's own preserved window (`compactMetadata.preservedMessages`), but that tail was written after the boundary, under the new summary, so following it leads back to the boundary. The walk repairs that one shape the way `~/claude-patches` step P does (`src/d1e.js`; the rule is in its `docs/invariant.md`): it restores the window's recorded order and connects the window's head to the nearest record of the same chain written before the boundary, renders the compaction summary there and opens an interval at it. Each join is **recorded** (the head's own record names that parent), **proven** (that record walks to the chain's one origin), or **UNPROVEN** (write position alone; also named in COVERAGE). Any other cycle ends the walk with a `CHAIN CYCLE` break.

The stdout report:
- **COVERAGE**, printed only when something is wrong: every chain break, every cycle the walk stopped at, every unproven join, every compaction in the file the walk never reached, and how many of the file's conversation entries were walked. A compaction listed there is in no interval, so more history exists than the table describes.
- **REPAIRED**, printed when the walk crossed a compaction cycle.
- **INTERVALS**, one line per interval: what opened it, its times, the size of its own rendering, and whether it is rendered (with its line range and size), held by the pseudocompaction that opened a later interval, live, or left out.

## Gotchas (don't re-learn these)
- **Read COVERAGE before trusting the table.** If it printed at all, the intervals describe less than the whole file.
- **A line is a whole message, so line count does not predict read size.** Use the sizes in the table.
- **Sidechain mode does not compare workers.** Render the predecessor and replacement transcripts separately, then compare decisions, file paths, hashes, unfinished checks, rejected approaches, and pending messages.
- A `fork-context-ref` has no UUID and is not linked through `parentUuid`; it is boundary metadata before the sidechain records, reported, not walked through.
- The live JSONL keeps growing, so counts drift between runs.
- **Each sender is marked in a different field, and a teammate in none.** Prose you typed carries `origin.kind = "human"` and stays yours when it quotes an agent's message block. A task notification carries `origin.kind = "task-notification"`; an older queued one carries only `commandMode: "task-notification"`. A message from a subagent or teammate of this session, or from another session, carries `origin.kind = "peer"` and `isMeta: true`, with its words in an `<agent-message from=...>` block (this session's agents) or a `<cross-session-message from=... from-name=... from-mode=...>` block (another session). A fork's coordinator carries `origin.kind = "coordinator"` and no block. A `<teammate-message>` record has no `origin` and no `isMeta` and is otherwise identical to typed prose, so the block is the only thing that identifies it. The renderer parses blocks only where a sender can have written them, never in a compaction summary or a harness injection, since those quote them.
- **A message delivered mid-turn exists only as a `queued_command` attachment.** Searching user records for something the operator or a peer said while a worker was busy finds nothing; search the attachments, or read the rendering, where the record says `queued`.
- Don't count "user turns" by role alone: a node can carry a `tool_result` and a `text` block together, and `[Request interrupted by user]` and slash-command records ride the user role. The `r` field settles this.
- A teleported session shows a tool-name seam (`bash_tool`->`Bash`, `view`->`Read`, `str_replace`->`Edit`, `create_file`->`Write`), a phase marker for where the session changed machines.

## Tests
```
python3 -P -B -m pytest -q ~/claude-skills/reingest-transcript/tests
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact-compaction
```
