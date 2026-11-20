// /pseudocompact replaces the context with what pseudocompact.py renders from the transcript, or
// with a short notice when given --truncate. It does this through the engine's own compaction, so
// the session keeps running and the transcript keeps the whole history before the
// compact_boundary that the engine writes. With --no-cut the rendering is added to the context
// as a message the model reads, and nothing is compacted. With --agent, pseudocompact.py writes
// into a subagent's transcript instead, and this session is not compacted.
//
// A plugin's hooks never answer an event its own code raised, so the compaction this plugin
// starts is answered by its companion plugin, pseudocompact-compaction (the folder beside this
// one in the reingest-transcript skill), which takes the summary from the compaction's
// instructions.
import type {
  ContextBreakdownDetail,
  EngineInterface,
  PromptAutocompleteInput,
  PromptAutocompleteSuggestion,
  Register,
  SessionContextBreakdown,
} from 'claude-code'

// The first characters of every summary pseudocompact.py writes (MARKER in extract.py).
const MARKER = '[pseudocompact] '
// A long transcript takes seconds to render. The timeout is ten minutes, the longest the engine
// lets a process run.
const RENDER_TIMEOUT_MS = 600_000

// pseudocompact.py's answer to the command; its `kind` says what this module does with it.
// pseudocompact.py parses the user's words and defines the options and their help; this module
// passes the words on unchanged.
// `tokens` is pseudocompact.py's estimate of the rendering. `window` is present when the report
// gets the line that splits the context window (windowLine()), and says whether the rendering
// replaces the messages (a cut) or is added after them (--no-cut).
type Report = {
  ok: boolean
  kind: 'help' | 'refused' | 'nothing' | 'dry-run' | 'agent' | 'compact' | 'reingest'
  message: string
  done?: string
  tokens?: number
  window?: 'replaces' | 'adds'
}

// The session's context as /context breaks it down (`b`), and the context window of the
// session's model (`model`); the breakdown measures against the auto-compact window, which can be
// smaller. `full` counts the messages with the token-count API when the window does not have a
// response yet, as right after a compaction; `summary` estimates them then. Undefined when the
// session's usage does not include a breakdown.
type Measured = { b: SessionContextBreakdown; model: number }

async function breakdown($: EngineInterface, detail: ContextBreakdownDetail): Promise<Measured | undefined> {
  const { context } = await $.session.usage({ breakdown: detail })
  return context.breakdown === undefined ? undefined : { b: context.breakdown, model: context.window }
}

const sum = (rows: { tokens: number }[]) => rows.reduce((total, row) => total + row.tokens, 0)
// The rows that stay when the messages go: the system prompt, the tools, the memory files and
// the rest. Tool schemas loaded on demand are outside the window, in rows of their own kind.
const staying = (b: SessionContextBreakdown) => b.categories.filter(row => row.kind === 'used' && row.name !== 'Messages')
const messagesOf = (b: SessionContextBreakdown) => b.categories.find(row => row.kind === 'used' && row.name === 'Messages')?.tokens ?? 0

// The context's sizes in tokens, which pseudocompact.py measures the rendering against. `limit`
// is the auto-compaction threshold (the context window when auto-compaction is off); `room` is
// the limit less what stays when the messages go, what a rendering that replaces the messages may
// take; `free` is the limit less what the context holds now, what a rendering added by --no-cut
// may take.
function sizes(b: SessionContextBreakdown): { limit: number; room: number; free: number } {
  const limit = b.isAutoCompactEnabled && b.autoCompactThreshold !== undefined ? b.autoCompactThreshold : b.rawMaxTokens
  return { limit, room: Math.max(0, limit - sum(staying(b))), free: Math.max(0, limit - b.totalTokens) }
}

// A size in tokens as pseudocompact.py's report gives one (ktok() in extract.py): `~42k`, `~3.1k`.
const approx = (tokens: number) =>
  Math.abs(tokens) >= 10_000 ? `~${Math.round(tokens / 1000)}k` : `~${(tokens / 1000).toFixed(1)}k`
// The window's size, which is exact: `1M`, `200k`.
const exact = (tokens: number) => (tokens >= 1_000_000 ? `${+(tokens / 1_000_000).toFixed(3)}M` : `${+(tokens / 1000).toFixed(1)}k`)
// A row's name as /context prints it, lower-cased inside a sentence: `system prompt`, `MCP tools`.
const lower = (name: string) => (/^[A-Z][a-z]/.test(name) ? name.charAt(0).toLowerCase() + name.slice(1) : name)
const listed = (words: string[]) => (words.length < 2 ? words.join('') : `${words.slice(0, -1).join(', ')} and ${words.at(-1)}`)

// The value of the report's `window` line: the auto-compact window split as /context splits it,
// so that the parts add up to the window. Without `rendering` the parts are the breakdown's rows.
// With it, they are the window as it would be with pseudocompact.py's estimate of the rendering
// in it, in place of the messages when it `replaces` them and after them otherwise; the free space
// is then what the other parts leave.
function windowLine({ b, model }: Measured, rendering?: { tokens: number; replaces: boolean }): string {
  const stays = staying(b)
  const messages = messagesOf(b)
  const buffer = b.categories.find(row => row.kind === 'buffer')
  const parts: string[] = []
  if (stays.length > 0) parts.push(`${approx(sum(stays))} ${listed(stays.map(row => lower(row.name)))}`)
  if (rendering === undefined || !rendering.replaces) parts.push(`${approx(messages)} messages`)
  if (rendering !== undefined) parts.push(`${approx(rendering.tokens)} rendering (estimate)`)
  if (buffer !== undefined) parts.push(`${approx(buffer.tokens)} ${lower(buffer.name)}`)
  const free =
    rendering === undefined
      ? (b.categories.find(row => row.kind === 'free')?.tokens ?? 0)
      : b.rawMaxTokens - sum(stays) - (rendering.replaces ? 0 : messages) - rendering.tokens - (buffer?.tokens ?? 0)
  parts.push(`${approx(free)} free space`)
  const size = b.rawMaxTokens === model ? `${exact(model)} tokens` : `${exact(b.rawMaxTokens)} tokens (the auto-compact window; the model's window is ${exact(model)})`
  return `${size}: ${parts.join('; ')}`
}

// The width of a field's label in pseudocompact.py's report (LABEL_WIDTH there).
const LABEL_WIDTH = 'transcript'.length

// `text`, a report of pseudocompact.py's, with the `window` line after its first line.
function withWindow(text: string, value: string): string {
  const cut = text.indexOf('\n')
  const line = `  ${'window'.padEnd(LABEL_WIDTH)}  ${value}`
  return cut < 0 ? `${text}\n${line}` : `${text.slice(0, cut)}\n${line}${text.slice(cut)}`
}

// The report's text with the window line, estimated from the breakdown `before` the rendering is
// in the context, when the report asks for the line.
function estimated(report: Report, before: Measured | undefined): string {
  if (report.window === undefined || before === undefined) return report.message
  return withWindow(report.message, windowLine(before, { tokens: report.tokens ?? 0, replaces: report.window === 'replaces' }))
}

// The option table that pseudocompact.py owns (COMMAND_OPTIONS), as `pseudocompact.py
// --options-json` prints it: each option's flag, value, help text and how its value completes.
type OptionRow = {
  flag: string
  value: string | null
  what: string
  complete: { kind: 'words' | 'list' | 'agents'; words: string[] } | null
}
type OptionTable = { options: OptionRow[]; help: string[] }

// The table, read when the session starts and again when this module reloads; the completion
// does not wait on a process.
let table: OptionTable | undefined

async function readTable($: EngineInterface): Promise<OptionTable | undefined> {
  try {
    const run = await $.process.run(['python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, '--options-json'], { timeoutMs: 30_000 })
    return run.exitCode === 0 ? (JSON.parse(run.stdout) as OptionTable) : undefined
  } catch {
    return undefined
  }
}

// The session's stopped agents, the ones --agent can write into, as `pseudocompact.py
// --agents-json` lists them from the session's subagents folder. $.agent.list() does not serve
// here: Claude Code drops a subagent from it some time after the subagent finishes.
type AgentRow = { id: string; name: string | null; description: string }
// How long a read of the list serves the completion, so that typing an --agent value runs
// pseudocompact.py once and not at every key.
const AGENTS_FOR_MS = 5000
let agents: { at: number; rows: AgentRow[] } | undefined

async function stoppedAgents($: EngineInterface): Promise<AgentRow[]> {
  const now = await $.clock.now()
  if (agents !== undefined && now - agents.at < AGENTS_FOR_MS) return agents.rows
  try {
    const run = await $.process.run(
      ['python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, '--agents-json', await $.session.id()],
      { timeoutMs: 30_000 },
    )
    const rows = run.exitCode === 0 ? (JSON.parse(run.stdout) as AgentRow[]) : []
    agents = { at: now, rows }
    return rows
  } catch {
    return []
  }
}

// The values that complete `typed`, the part of the word already typed, for an option.
async function values($: EngineInterface, option: OptionRow, typed: string): Promise<PromptAutocompleteSuggestion[]> {
  const complete = option.complete
  if (complete === null) return []
  if (complete.kind === 'agents') {
    return (await stoppedAgents($))
      .filter(agent => agent.id.startsWith(typed) || (agent.name ?? '').startsWith(typed))
      .map(agent => ({
        text: agent.id,
        label: agent.name === null ? agent.id : `${agent.id} (${agent.name})`,
        description: agent.description,
      }))
  }
  if (complete.kind === 'words') return complete.words.filter(word => word.startsWith(typed)).map(word => ({ text: word }))
  // A comma-separated list completes its last item, after the items already typed.
  const cut = typed.lastIndexOf(',') + 1
  const done = typed.slice(0, cut)
  const have = new Set(done.split(',').filter(word => word !== ''))
  return complete.words
    .filter(word => word.startsWith(typed.slice(cut)) && !have.has(word))
    .map(word => ({ text: done + word, label: word }))
}

// The rows the typeahead offers for the word at the cursor of a /pseudocompact draft: the
// options not yet given, and the values of the option before the word or before its `=`.
async function completions($: EngineInterface, e: PromptAutocompleteInput): Promise<PromptAutocompleteSuggestion[]> {
  const head = /^\s*\/pseudocompact\s+/.exec(e.text)
  if (head === null || table === undefined || e.start < head[0].length) return []
  const before = e.text.slice(head[0].length, e.start).split(/\s+/).filter(word => word !== '')
  const byFlag = new Map(table.options.map(option => [option.flag, option]))
  const eq = e.token.startsWith('--') ? e.token.indexOf('=') : -1
  if (eq > 0) {
    const option = byFlag.get(e.token.slice(0, eq))
    if (option === undefined) return []
    const prefix = e.token.slice(0, eq + 1)
    return (await values($, option, e.token.slice(eq + 1))).map(row => ({ ...row, text: prefix + row.text }))
  }
  const previous = byFlag.get(before.at(-1) ?? '')
  if (previous !== undefined && previous.value !== null && !e.token.startsWith('-')) return values($, previous, e.token)
  if (!e.token.startsWith('-')) return []
  const given = new Set(before.map(word => word.split('=')[0]))
  const rows: PromptAutocompleteSuggestion[] = table.options
    .filter(option => option.flag.startsWith(e.token) && !given.has(option.flag))
    .map(option => ({ text: option.flag, label: option.value === null ? option.flag : `${option.flag} ${option.value}`, description: option.what }))
  const help = table.help.find(word => word.startsWith('--'))
  if (help !== undefined && help.startsWith(e.token)) rows.push({ text: help, description: 'what /pseudocompact does, and its options' })
  return rows
}

// The noun the companion plugin adds to `$` (its type is declared in
// pseudocompact-compaction/types/index.d.ts). It is written as a cast, not a dependency, so that
// /pseudocompact still loads, says what is missing and does dry runs when the companion is not
// there.
type Answerer = { pseudocompactCompaction: { marker: () => Promise<string> } }

// Whether the companion plugin that answers the compaction is loaded.
async function answererLoaded($: EngineInterface): Promise<boolean> {
  try {
    return (await ($ as unknown as Answerer).pseudocompactCompaction.marker()) === MARKER
  } catch {
    return false
  }
}

const reason = (error: unknown) => (error instanceof Error ? error.message : String(error))

// Starts a compaction with `summary` as its instructions; the companion plugin answers it with
// the summary as the whole conversation. Then appends a notice that says how the compaction
// went: a transcript row that the user sees and the model does not read. After a compaction
// with the summary, the notice is the report's `done` with the window line measured as /context
// measures it, or estimated from the breakdown `before` when the session does not give one.
async function compact($: EngineInterface, summary: string, report: Report, before: Measured | undefined): Promise<void> {
  let outcome: string
  try {
    const result = await $.session.compact({ instructions: summary })
    if (result.skip !== undefined) outcome = `Not pseudocompacted: ${result.skip}`
    else if (!result.messages.some(row => row.text === summary))
      outcome = 'The context was compacted, but not with the rendering: a plugin answered the compaction with messages of its own.'
    else {
      const done = { ...report, message: report.done ?? report.message }
      const after = report.window === undefined ? undefined : await breakdown($, 'full').catch(() => undefined)
      outcome = after === undefined ? estimated(done, before) : withWindow(done.message, windowLine(after))
    }
  } catch (error) {
    outcome = `Not pseudocompacted: ${reason(error)}`
  }
  await $.session
    .append({ message: { type: 'system', content: [{ type: 'text', text: outcome }] } })
    .catch(() => $.ui.toast(outcome))
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'pseudocompact',
      description: 'Replace the context with a rendering of this conversation, or add one with --no-cut; --help lists the options',
      argumentHint: '[--dry-run] [--no-cut] [--truncate] [--agent ID] [--help]',
    })
    table = await readTable($)
    return next(e)
  })

  on('prompt.autocomplete', { text: /^\s*\/pseudocompact\s/ }, async ($, e, next) => {
    const own = await completions($, e)
    if (own.length === 0) return next(e)
    const beneath = await next(e)
    return { suggestions: [...beneath.suggestions, ...own] }
  })

  on('command.run', { command: 'pseudocompact' }, async ($, e) => {
    const before = await breakdown($, 'summary')
    const measured = before === undefined ? undefined : sizes(before.b)
    const argv = [
      'python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, await $.session.id(),
      `--command=${e.args}`, `--answerer=${(await answererLoaded($)) ? 'yes' : 'no'}`,
      ...(measured === undefined
        ? []
        : ['--budget', String(measured.room), '--free', String(measured.free), '--limit', String(measured.limit)]),
    ]
    $.ui.status('pseudocompact: rendering the transcript')
    let run
    try {
      run = await $.process.run(argv, { timeoutMs: RENDER_TIMEOUT_MS })
    } catch (error) {
      return { text: `Not pseudocompacted: the run of pseudocompact.py failed (${reason(error)}).` }
    } finally {
      $.ui.status(undefined)
    }
    const cut = run.stdout.indexOf('\n')
    let report: Report
    try {
      report = JSON.parse(cut < 0 ? run.stdout : run.stdout.slice(0, cut)) as Report
    } catch {
      return {
        text: `Not pseudocompacted: pseudocompact.py exited with code ${run.exitCode} and did not print a report.\n${run.stderr.trim()}`,
      }
    }
    if ((report.kind !== 'compact' && report.kind !== 'reingest') || !report.ok) return { text: estimated(report, before) }
    if (run.isStdoutTruncated) {
      return {
        text: `${report.kind === 'reingest' ? 'Not reingested' : 'Not pseudocompacted'}: the rendering is longer than the 4 MiB of output that Claude Code returns from a process run.`,
      }
    }
    // --no-cut: the rendering goes into the context as a message the model reads after the
    // command's output, and the user does not see it.
    if (report.kind === 'reingest') return { text: estimated(report, before), context: [run.stdout.slice(cut + 1).trimEnd()] }
    // The engine compacts between turns only, and the command holds the turn until it answers,
    // so a timer starts the compaction after the command has answered.
    const summary = run.stdout.slice(cut + 1).trimEnd()
    $.clock.after(0, () => void compact($, summary, report, before))
    return { text: report.message }
  }).catch(() => ({ text: 'Not pseudocompacted: the /pseudocompact hook failed, and the context is unchanged.' }))

  // Draws the command's output row line by line, as pseudocompact.py lays it out, after a dim
  // gutter like the engine's. The row's text starts with the plugin's name, which this drawing
  // leaves out. A field's label, which starts with a letter or a dash, is dim and an option's
  // name bold, so the values stand out; a row that the engine marks as an error is drawn by the
  // engine.
  on('ui.render', { component: 'CommandOutput', props: { command: 'pseudocompact' } }, ($, e, next) => {
    if (e.props.isErrored) return next(e)
    const { Box, Text } = $.ui.resolve(e)
    const name = `${$.plugin.name}: `
    const text = e.props.text.startsWith(name) ? e.props.text.slice(name.length) : e.props.text
    return (
      <Box flexDirection="row">
        <Text dimColor>{'  ⎿  '}</Text>
        <Box flexDirection="column">
        {text.split('\n').map(line => {
          const labelled = /^ {2}([A-Za-z-]\S*(?: \S+)?)( {2,})(\S.*)$/.exec(line)
          if (labelled === null) return <Text>{line === '' ? ' ' : line}</Text>
          const [, label = '', gap = '', value = ''] = labelled
          return (
            <Text>
              {'  '}
              {label.startsWith('--') ? <Text weight="bold">{label}</Text> : <Text dimColor>{label}</Text>}
              {gap}
              {value}
            </Text>
          )
        })}
        </Box>
      </Box>
    )
  })

  // The rendering is one long user message, which the engine draws in full like a typed prompt
  // (its isExpanded is true in every view). The row shows its first line, which says what it
  // contains; the model reads all of it, and the transcript keeps it. The summary is stored
  // without an origin, and the engine renders such a message with the origin kind
  // `unclassified`; a typed prompt has a different origin kind, so it never reaches this hook.
  on('ui.render', { component: 'UserMessage', props: { origin: { kind: 'unclassified' } } }, ($, e, next) => {
    const { text } = e.props
    if (!text.startsWith(MARKER)) return next(e)
    const end = text.indexOf('\n')
    const records = end < 0 ? 0 : text.slice(end + 1).split('\n').length - 1
    const follow = records === 1 ? '1 record follows' : `${records} records follow`
    const line = end < 0 ? text : records > 0 ? `${text.slice(0, end)} (${follow})` : text.slice(0, end)
    return next({ ...e, props: { ...e.props, text: line } })
  })
}
