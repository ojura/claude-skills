---
name: reingest-transcript
description: Read back what the context lacks from a session's or a subagent's transcript, by compaction interval and topic
when_to_use: Use it after a compaction, when you need exact earlier content such as strings, code, decisions or the order of actions. Use it for the light resume of an agent whose prompt cache has expired, in which a fresh agent reads the transcript of the agent it replaces, or pseudocompact.py shrinks the stopped agent's transcript before SendMessage resumes it. The same script shrinks a stopped subagent whose context is full. Load the skill before running pseudocompact.py and to find out what /pseudocompact did.
---

# Reingest transcript

`extract.py` renders the conversation in a transcript, cut into compaction intervals, and reports what each interval is and where it is in the output. The `pseudocompact` plugin in this folder adds `/pseudocompact`, which replaces the live context with such a rendering through Claude Code's own compaction, or with `--no-cut` adds the rendering to the context. Its `pseudocompact.py` does the same to the transcript of a session or subagent that is not running.

## Rendering a transcript
The compaction note "read the full transcript at: `<path>.jsonl`" names the main session's transcript. A worker's transcript is `<session-id>/subagents/agent-<id>.jsonl` beside it, or `<session-id>/subagents/workflows/<workflow>/agent-<id>.jsonl` for a workflow's agent. `extract.py` and `pseudocompact.py` take a transcript as a path, or as its file name under `~/.claude/projects` with or without `.jsonl`: a session id, or `agent-<id>`, which they find in those folders. A file name that two transcripts have is refused with both paths; pass one of them.

```
# What the live context lacks, read back by the conversation itself
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <SESSION.jsonl | session id> /tmp/turns.jsonl

# One worker's own records, for its successor
python3 -P -B ~/.claude/skills/reingest-transcript/extract.py <agent-ID.jsonl> /tmp/sidechain.jsonl --scope sidechain
```
- `--scope main` (default) renders a main session's transcript, and `--scope sidechain` a worker's transcript, which holds that worker's own `isSidechain` records. The transcript of a fork of the main session does not contain the conversation the fork inherited: its `fork-context-ref` names the parent's last message in that conversation, and the report shows that message. Each scope refuses the other scope's transcript, since it does not find any of its own records there.
- `--topics` says what to render, comma-separated, or `all`. The default is `user,assistant,tool-call-descr`.
  - `user`: the user role's text: typed prompts, other agents' messages, task notifications, text the harness adds (shortened, see `--meta`), interrupt markers, local slash commands and their output.
  - `assistant`: the model's text.
  - `thinking`: the model's thinking, where the transcript kept its text.
  - `tool-calls`: each call's name, id and input, string values cut to `--cap` characters (default 300; 0 keeps them whole).
  - `tool-call-descr`: each call's name and its `description` input. Bash, Agent and Monitor calls nearly always have one; for a call without one (Read, Edit, Write, SendMessage, Skill and others) it is the call's arguments on one line, string arguments first, cut to 80 characters.
  - `tool-results`: each call's result, cut to `--cap` characters.
  When both `tool-calls` and `tool-call-descr` are given, `tool-calls` applies, since the full input includes the description.
- `--intervals` says which intervals to render: `missing`, `live`, `all`, and numbers or ranges such as `3` or `2-4`, 1 being the oldest. The default is `missing` for `--scope main` and `missing,live` for `--scope sidechain`, because a worker's records are read by a successor, whose context does not include them. See Intervals below.
- `--last N` keeps only the newest N of the selected intervals, counting those it renders and those it copies from a pseudocompaction; `--budget TOKENS` keeps the newest that fit in that many tokens, at two bytes to a token, as every size the script gives.
- `--meta stub|drop|keep` says what happens to text the harness adds as a user message, an `isMeta` user record without a sender, such as a skill's contents: `stub` (the default) shortens it to its first line, `drop` leaves it out, and `keep` keeps it whole, for when that text is itself what you need. A single skill load can be over a thousand lines. A local command's caveat is left out in every mode.
- `--format jsonl` (default) or `--format md`, the records as plain text, each under a banner line, for reading by eye.

Read the gaps first if the report lists any, then the INTERVALS table, then the lines it points to. Each rendered interval's line range comes with its size in tokens. The `Read` tool reads at most 25k tokens per call, so for each rendered interval larger than 20k tokens the PAGES list at the end of the report gives the line ranges to read, one `Read` call with `offset` and `limit` each.

## Output records
One JSON record per line:

```json
{"r":"head","scope":"main","topics":["user","assistant","tool-call-descr"],"intervals":[3,4],"of":5,"src":"..."}
{"r":"interval","k":3,"start":"<uuid>","opened":"compaction (auto)","from":"...","to":"..."}
{"i":1188,"r":"summary","t":"This session is being continued ..."}
{"i":1190,"r":"user","t":"..."}
{"i":1193,"r":"asst","t":"..."}
{"r":"calls","x":[{"i":1194,"n":"Bash","d":"List the skills repo"},{"i":1195,"n":"Read","d":"file_path=/home/juraj/x.py limit=40"}]}
{"i":1199,"r":"team","queued":true,"msgs":[{"from":"navines-lead","addr":"uds:/run/user/1000/cc-socks/42.sock","mode":"bypass","t":"..."}]}
```

`i` is the number of the line of the transcript (`src`) that holds the record, counted as `sed -n '<i>p'` counts them, and in a calls record each call has the `i` of its `tool_use`. It does not depend on the topics, the intervals or the format, and Claude Code only appends to a transcript, so a call or a message has the same `i` in every rendering of the transcript and can be looked up in one rendering by its `i` from another. `sed -n '<i>p' <src>` prints the record whole; a call's result is in the later record whose `tool_result` names the call's id. To read a call's input and result without that search, render its interval with `--topics tool-calls,tool-results --cap 0` and take the call with the same `i`; a pseudocompaction's legend gives this command to the agent it resumes. A record copied from a pseudocompaction keeps the `i` that its summary wrote. Records that the script writes itself, such as an interval marker or a break note, do not have one.

`r` says what a record is:
- **user**: text the user typed.
- **team**: a message from another agent: a teammate, a subagent, another session, the coordinator that started a fork, or the parent's directive in a fork's first message. `from` is the sender's name; a teammate's message can add its `summary`; a message from another session adds `addr` (the address a reply goes to) and `mode` (the sender's permission mode); `agent` is the sender's task id when it differs from `from`.
- **task**: a task notification.
- **meta**: text the harness adds, by default shortened to its first line.
- **sys**: interrupt markers, local slash commands and their output, a subagent's brief, and other text the harness adds.
- **fork**: where a forked worker started, at the harness's fork boilerplate. `"own": true` marks the fork that started the transcript's worker, the newest boilerplate on its path, and `t` holds that boilerplate. A fork record without `own` is an earlier fork: super-subagent copies the source worker's records into a child's transcript, the source's own fork message among them, and `t` says it was left out. The records before the own fork record are the source worker's conversation.
- **asst**: the model's text. **think**: its thinking.
- **calls**: the tool calls of one response, whose records share a `message.id`, under every set of topics. Each call in `x` has `i`, the line of its `tool_use`, `n` the tool, `d` its description or else its arguments, `id` and `in` its id and input, `out` its result, and `err` true when the result is an error, as the topics ask.
- **summary**: a compaction's summary.
- **interval**: where an interval starts; `"resumed": true` where its own records go on after records copied from a pseudocompaction.
- **copied**: where the records copied from a pseudocompaction summary start; `holds` lists their intervals.
- **break**: a note where the rendering could not follow a message's recorded parent link, or repaired a compaction whose parent links loop, saying what it did.

`queued: true` marks a message that arrived while a turn was running. Agent messages and task notifications are parsed into fields, and the boilerplate the harness repeats around them is dropped; a team record keeps any other text around them.

The head record names the scope, the topics and the rendered intervals. In sidechain mode it also names the worker (`agent`) and, under `fork`, its `fork-context-ref`: `parentSessionId` and `parentLastUuid`, and, when that record is in the parent's transcript, its time (`at`) and its text or tool calls cut to 100 characters (`after`).

## Intervals
The conversation is cut at its compactions: interval 1 runs from the first message to the first compaction, the live interval from the last compaction to the newest message. `opened` says what started each one: `session start`; `compaction (auto)` or `compaction (manual)` for a summary by Claude Code's summarizer; `pseudocompaction` for a summary that /pseudocompact or pseudocompact.py wrote (its boundary's trigger is `manual` too); or `pseudocompaction --truncate`. A fork's pseudocompaction, which has no boundary, opens its interval at the summary itself.

A summary that `/pseudocompact` wrote contains the intervals it rendered, and its head record lists them in `holds`, by the uuid each interval starts at. A rendering that includes an interval opened by such a summary copies the summary's records, under their own interval markers, instead of rendering those intervals again from the transcript. `missing` therefore adds, newest first, every interval that the reader does not have yet. The reader has the live interval when the conversation reads itself back, every interval already in this rendering, and every interval contained in the pseudocompaction that opens one of those. After a series of pseudocompactions that each kept every interval, the live interval alone covers everything, since each summary also lists what it copied. An interval that a pseudocompaction left out by its limit counts as missing again.

An interval that a summary contains and that is also rendered from the transcript (say with `--intervals all`) is shown once, from the transcript. Copied records are shown as the earlier summary wrote them, so they keep the wording of the version of this skill that wrote that summary; render an interval from the transcript to see it as the current version renders it. The summaries that Claude Code's summarizer and `--truncate` write do not contain earlier intervals, so the intervals before them count as missing; after a truncation, the next default `/pseudocompact` brings them back.

When this skill is used by hand in the conversation, the intervals it read back still count as missing, and the next rendering renders them again from the transcript. Its content arrives in tool results, which the default topics leave out, and its reads are whatever the model chose, often a `sed` range or a `grep`, so the transcript does not show which intervals it read whole.

## /pseudocompact
`/pseudocompact` replaces the context with a rendering of the transcript, made by `pseudocompact/pseudocompact.py`, and the session keeps running: Claude Code writes a `compact_boundary` whose `logicalParentUuid` names the last record before it, so the parent links still lead from the summary back through the whole history. The summary is one user message. Its first line starts with `[pseudocompact] ` and says what it contains, and the transcript view shows only that line and the number of records after it; the model reads all of it.

```
/pseudocompact [--help] [--dry-run] [--no-cut | --truncate] [--agent ID [--auto-fork-point | --move-fork-point | --keep-fork-point] [--force]] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep]
```
- `--help` (also `-h` or `help`) says what the command does and lists the options. The prompt box completes the options as they are typed, and the values of `--topics`, `--intervals` (its words), `--meta` and `--agent` (the session's agents that are not running), after a space or after `=`; the plugin reads them from pseudocompact.py's option table, which `pseudocompact.py --options-json` prints.
- `--agent ID` writes the pseudocompaction into that subagent's transcript instead, for its next resume (see Pseudocompacting a subagent).
- With no options it renders `missing,live`, which comes to every interval, newest first: the live interval, which the compaction takes out of the context; each interval that an earlier pseudocompaction contains, copied from that pseudocompaction's summary; and every other interval, rendered from the transcript. It keeps the newest of them that fit together in half of the room the context has, so the conversation has the other half to go on in. The room is the auto-compaction threshold (the context window when auto-compaction is off) less what stays when the messages go: the system prompt, tools, memory files and the rest. Each interval is measured as it renders under the chosen topics, at two bytes to a token (see the sizes under How the conversation is followed), so `--topics user` fits more of them. The live interval stays even when it takes more than half of the room.
- `--last N` keeps the newest N intervals instead, and an explicit `--intervals` keeps what it names; a rendering larger than the whole room is then refused, and the answer names the `--last` that fits.
- `--truncate` replaces the context with a short notice.
- `--no-cut` adds the rendering to the context instead of replacing the context with it, and nothing is compacted: the rendering goes in as a message that the model reads after the command's output and the user does not see. By default it renders `missing`, the intervals the context lacks: the live interval is in the context already, and so are the intervals that the live interval's summary contains. It keeps the newest of them that fit in half of the context's free space, the auto-compaction threshold less what the context holds now, and refuses when not even the newest one fits there. Its first line says the intervals were added to the context, and its head record has `"pseudocompact": "added"`, so a later rendering does not read it as a summary that contains intervals; there it is a harness injection, shortened to one line like the others. With `--agent ID` it appends the rendering after the agent's newest record, so the agent resumes with its whole context and the rendering after it; the free space is then this session's threshold less the agent's context at its newest response.
- `--dry-run` shows what the context would hold, with the INTERVALS table, and changes nothing.

When the command does not compact, it answers at once. A dry run starts with "Dry run, nothing changed" and a refused rendering with "Not pseudocompacted"; then come the facts as aligned fields, any gaps in the rendering, and, in a dry run or a refusal for size, the INTERVALS table. Words it cannot use get one sentence saying what is wrong with them, followed by "/pseudocompact --help lists the options." Otherwise the command answers that the rendering is ready, and since Claude Code compacts only between turns and a command holds the turn while it runs, a timer starts the compaction after the command has answered. A notice row then says how the compaction went; after a pseudocompaction it starts with "Pseudocompacted" and lists the same fields.

The first field, `window`, splits the window that `/context` measures against as `/context` splits it, so that its parts add up to the window: what stays when the messages go (the system prompt, tools, memory files and the rest), the messages, the auto-compaction buffer and the free space. That window is the model's context window, or the auto-compact window when the settings set a smaller one, and the line then names it as such. In the notice after a pseudocompaction the plugin counts them as `/context` counts them, with the token-count API, after the compaction has put the rendering in the context. In a dry run and with `--no-cut` the rendering is pseudocompact.py's estimate at two bytes to a token, which comes out higher than the API's count, in place of the messages or after them. When the session's usage does not include a breakdown, the plugin does not pass the sizes, and the first line gives the rendering's estimated size instead.

### The two plugins
A plugin's hooks never answer an event that its own code raised, so the plugin that starts the compaction cannot answer it. `pseudocompact` registers the command and starts the compaction with the summary as its instructions; `pseudocompact-compaction` answers any main-conversation compaction whose instructions are such a summary, with the summary as the whole conversation, and the summarizer does not run. It also adds `$.pseudocompactCompaction`, whose `marker()` /pseudocompact calls before each run to check that this plugin is loaded; without this plugin, Claude Code's summarizer would run with the summary as its instructions. Both are folders of this skill. Claude Code loads a plugin folder that is linked into `~/.claude/skills`, so each needs its own link there:

```
ln -s ~/claude-skills/reingest-transcript/pseudocompact ~/.claude/skills/pseudocompact
ln -s ~/claude-skills/reingest-transcript/pseudocompact-compaction ~/.claude/skills/pseudocompact-compaction
```

A session started before the links were made loads them after `/reload-plugins`.

## Framing in a worker's transcript
A worker's transcript keeps the framing that the harness and super-subagent put around messages; the rendering keeps the words and drops the framing:
- "The user sent a new message while you were working:" and its closing paragraph: a `user` record, `queued`.
- "The coordinator sent a message while you were working:" and "Address this before completing your current task.": a `team` record from `coordinator`, `queued`.
- `<fork-boilerplate>`: a `fork` record, with the boilerplate for the fork that started the worker and without it for an earlier one; a directive after it in the same message ("Your directive: ...") is a `team` record from `parent`. super-subagent ends each child's copy with the same message.
- A task notification's "[SYSTEM NOTIFICATION - NOT USER INPUT]" preamble: dropped; the notification is a `task` record.

## Pseudocompacting a transcript that is not running
```
python3 -P -B ~/.claude/skills/pseudocompact/pseudocompact.py <session id | SESSION.jsonl> --write [--agent ID] [--auto-fork-point | --move-fork-point | --keep-fork-point] [--force] [--no-cut | --truncate] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep] [--budget TOKENS] [--dry-run] [--json]
```
`--write` appends the pseudocompaction that `/pseudocompact` would make to the transcript itself, for a session or subagent that is not running. A main session is resumed with `claude --resume <id>` afterwards; a subagent, named with `--agent ID` (its file is `<session>/subagents/agent-<ID>.jsonl`, or in a workflow's folder under it), is resumed by the next `SendMessage` to it, with the same agent id. The other options and their defaults are the same as `/pseudocompact`'s. Without `--budget`, the room is the largest context the transcript's own records show: an auto-compaction's `preTokens`, or else the largest request one of its responses reports. That size includes the system prompt and tools, which `/pseudocompact`'s room leaves out. Only records are appended, so the report's `truncate -s <bytes> <file>` line undoes the write as long as nothing was appended after it: the line names the file's size after the write and the summary's uuid, and with `--json` the report has them as `undo` (`truncateTo`, `whileSize`, `whileLastUuid`), so check the file still has that size before truncating. Without `--write`, the script prints the report and the summary and changes nothing.

What it appends is what Claude Code reads on a resume:
- A main session: a `compact_boundary` whose `logicalParentUuid` names the newest message, the summary as a user message under it, and a `last-prompt` naming the summary, since a resume starts from the message that the file's last `last-prompt` names.
- A subagent that is not a fork: the same boundary and summary, with the subagent's `isSidechain` and `agentId`. A resume starts from the agent's newest record that is not the parent of another of its records, and follows `parentUuid` back to the boundary.
- With `--no-cut`, in any of these: the rendering as one user message with `isMeta`, whose `parentUuid` names the newest record, and for a main session a `last-prompt` naming it. Nothing is cut and a fork's `fork-context-ref` stays. Without `--budget` the free space is the largest context the records show less the context at the newest response.
- A fork: the summary as a user message with a null `parentUuid` and a `logicalParentUuid` naming the newest message, and no boundary. On a resume Claude Code puts the parent's conversation, up to the `fork-context-ref`'s `parentLastUuid`, in front of the agent's records, and then cuts the request at its last `compact_boundary`, so a boundary would leave the fork without its inherited conversation. A new `fork-context-ref` can also make the fork's inherited conversation run to its parent's newest message: the newest user or assistant record, or, while the parent's newest response waits on a tool call (as when the parent runs this command), the newest one before that response. `--move-fork-point` always moves it there and `--keep-fork-point` never does. `--auto-fork-point`, the default, moves it while the parent's prompt cache still holds the parent's conversation, that is while the parent's newest response is younger than the lifetime its responses wrote (an hour when any wrote `ephemeral_1h`, else five minutes), and keeps it otherwise, or when the parent's transcript records no response that used the cache. The reason is that a fork's own requests do not keep its old end in the cache: the breakpoint Claude Code pins at a fork point is written when the fork starts, with the fork's five-minute lifetime, and in the one fork whose cache readings were checked, its later reads of longer prefixes did not refresh it. Moving to a parent whose cache has expired would rewrite the parent's longer conversation instead of the fork's shorter one. The report's `fork point` line says which happened and why. A resume uses the last `fork-context-ref` in the file.

Each of the findings below stops the write and names itself; `--force` writes anyway, and the report then lists each finding it overrode under `warning (--force):`, and as `warnings` with `--json`. It stops at a main session that a running process holds, which it finds from the process's `~/.claude/sessions/<pid>.json`. For a subagent it stops:
- while background work the subagent started has not reported back: a call it ran in the background (`run_in_background`, a Bash result's "running in background with ID", an Agent result's `agentId`) whose task notification is not in its transcript. That notification resumes the subagent even after its run finished, so this holds whatever its metadata says.
- while its own newest record (not counting what a pseudocompaction wrote) is younger than ten minutes, the longest a tool call runs, unless its metadata (`agent-<id>.meta.json`) says `"finished": true`. A subagent whose newest call has a result can still be waiting on the model's next response, so a pending call is not required.

Nothing on disk shows a message on its way to a subagent (a SendMessage or a teammate's message), and such a message resumes it too; nor does it tell an in-process agent that waits for messages, such as a teammate, from a stopped one. Run it on a subagent that has stopped, and do not send it a message until the write is done.

## Pseudocompacting a subagent
A parent shrinks a stale or full subagent, or light-resumes a stale fork, in two steps: `pseudocompact.py <session> --write --agent <id>`, then `SendMessage` to `<id>`. `/pseudocompact --agent <id>` does the first step from the main prompt. The subagent keeps its id, so SendMessage from the parent, its teammates and the coordinator still reaches it by that id.

For a fork this is the light resume: when the fork point moves to the parent's newest message (by default, while the parent's prompt cache holds the parent's conversation), the resumed request reads that conversation from the cache, which the parent's own requests keep warm, and adds only the rendering of the fork's own records. When the parent's cache has expired, the default keeps the fork point, and the request writes the shorter of the two uncached conversations. A subagent that is not a fork resumes with its own system prompt and the rendering.

When a worker has been forked several times, read the history in order. The last fork is the worker you are resuming. If its fork record is included, `"own": true` marks where its own conversation begins.

## How the conversation is followed
The script starts at the newest message and follows each message's parent link back to the first message; the branches the conversation left, such as an edited prompt or a retried response, are left out. `--scope main` takes the records without `isSidechain`, the records of a main session's transcript, and `--scope sidechain` the records with it, the records of a worker's transcript. Both follow `logicalParentUuid` where a record has one and `parentUuid` otherwise, which leads through compaction boundaries; subagents can compact on their own, and the sidechain scope follows their boundaries the same way. `<system-reminder>` blocks are removed.

A message that arrives while a turn is running is not written as a user message. The harness writes it as an `attachment` record of type `queued_command`, with the text in `attachment.prompt` and the sender in `attachment.origin`, and shows it to the model inside a system-reminder. That attachment is the only record of the message, so the script treats it as a turn, and when it is the newest record, such as the user's last word to a worker that then died, the rendering ends with it.

**A parent that was never written.** A killed process leaves a `last-prompt` naming a message it never wrote, and the next start makes that missing uuid the parent of its first message. The script then goes on from the newest message written before it. That link is inferred, not recorded: the rendering gets a `{"r":"break"}` record at that point, the report lists it among the gaps, and the messages on either side may not have followed each other.

**A compaction whose parent links loop.** A compaction keeps the last few messages before it verbatim (`compactMetadata.preservedMessages`). It can write them under its new summary while its boundary's `logicalParentUuid` names the last of them, so the links lead from the boundary through the kept messages and the summary back to the boundary. The script repairs that one layout the way the preserved-tail repair in `~/claude-patches/src/d1e.js` does (the rule is in `~/claude-patches/docs/invariant.md`): it links the kept messages in their recorded order, links the first of them to the nearest record of the same conversation written before the boundary, and starts the compaction's interval at that link, with its summary first and the kept messages after it. The report lists each repair with that record, and says when the first kept message also names that record as its parent. A placement by position is not a gap: the kept messages are the last messages before the compaction, so the record they follow is the last one written before the boundary that is not one of them. A compaction at the start of a file, with no record before its boundary, is not repaired, and the rendering starts at it. Any other loop also stops the rendering, with a break record; it is a gap when messages written before it are left out.

The report on stdout:
- **Gaps in the rendering**, printed only when the rendering lacks part of the conversation: each message whose parent was never written, each loop that leaves earlier messages out, and each compaction in the file whose parent links do not lead to the rendered conversation. A compaction listed there is not in any interval, so the file has more history than the table describes. A compaction on a branch the conversation left, whose links lead back to the rendered conversation, is not a gap.
- **Repaired compactions**, printed when the rendering crossed a compaction whose parent links loop: for each, how many kept messages it has and which record they follow.
- **INTERVALS**, one line per interval: what opened it, the times of its first and last records, its own size (its records as JSONL, without records copied from a pseudocompaction), and whether it is rendered (with its lines in the output, their size, copied records included, and the number of its pages when it has more than one), contained in the pseudocompaction that opened a later interval, live, or left out.
- **PAGES**, printed when a rendered interval is larger than 20k tokens: for each such interval, the line ranges that cut it into pages of at most 20k tokens, each with its size. A single line larger than that is a page of its own, and the list names it, since the `Read` tool shows only the start of such a line. `--format md` breaks a record's text at its own line breaks, and a smaller `--cap` shortens tool inputs and results.

Every size is in tokens at two bytes to a token, the estimate Claude Code itself makes for a `.jsonl` file. The `Read` tool counts tokens with the API instead. By that count, renderings with the default topics have 2.2 to 2.5 bytes to a token, so the sizes here are 10 to 25% above what the `Read` tool counts for them; renderings of tool results with `--cap 0` have 1.9 to 2.3, from 5% below to 12% above; `--format md` has 2.5 to 2.6. A page of 20k tokens therefore comes to at most about 21k by the `Read` tool's count, within its 25k.

## Gotchas
- **Read the gaps before trusting the table.** If the report lists any, the rendering lacks part of the conversation.
- **A line is a whole message, so the line count does not predict the read size.** Use the sizes in the table and the ranges in PAGES.
- **To compare a worker with its replacement, render each one.** Sidechain mode renders one worker; compare decisions, file paths, hashes, unfinished checks, rejected approaches, and pending messages yourself.
- A `fork-context-ref` has no UUID and no `parentUuid`. It is reported as the point where the inherited conversation ends, and the parent links do not pass through it.
- A running session's transcript keeps growing, so counts change between runs.
- **Each sender is marked in a different field, and a `<teammate-message>` only by its block.** Text the user typed has `origin.kind = "human"` and stays the user's when it quotes an agent's message block. A task notification has `origin.kind = "task-notification"`, or, when the producer of a queued one does not give it an origin, only `commandMode: "task-notification"`, which Claude Code reads as a task notification too. A message from a subagent or teammate of this session, or from another session, has `origin.kind = "peer"` and `isMeta: true`, with its words in an `<agent-message from=...>` block (this session's agents) or a `<cross-session-message from=... from-name=... from-mode=...>` block (another session). A fork's coordinator has `origin.kind = "coordinator"` and no block. A plugin's message has `origin.kind = "plugin"` and renders as text the harness adds. A `<teammate-message>` record has neither `origin` nor `isMeta` and is otherwise identical to typed text, so the block is the only thing that identifies it. The renderer parses blocks only where a sender can have written them, never in a compaction summary or in text the harness added, since those quote them.
- **A message delivered mid-turn exists only as a `queued_command` attachment.** Searching the user records for something the user or a peer said while a worker was busy does not find it; search the attachments, or read the rendering, where the record says `queued`.
- Don't count "user turns" by role alone: one record can have a `tool_result` and a `text` block together, and `[Request interrupted by user]` and slash-command records are user-role records too. The `r` field tells them apart.
- In a teleported session the tool names change partway (`bash_tool` to `Bash`, `view` to `Read`, `str_replace` to `Edit`, `create_file` to `Write`), at the point where the session changed machines.

## Tests
```
python3 -P -B -m pytest -q -p no:cacheprovider ~/claude-skills/reingest-transcript/tests
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact
claude plugin test ~/claude-skills/reingest-transcript/pseudocompact-compaction
```
