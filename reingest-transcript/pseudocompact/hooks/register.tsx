// /pseudocompact replaces the context with what pseudocompact.py renders from the transcript, or
// with a short notice when given --truncate. It does this through the engine's own compaction, so
// the session keeps running and the transcript keeps the whole history before the
// compact_boundary that the engine writes. With --agent, pseudocompact.py writes into a
// subagent's transcript instead, and this session is not compacted.
//
// A plugin's hooks never answer an event its own code raised, so the compaction this plugin
// starts is answered by its companion plugin, pseudocompact-compaction (the folder beside this
// one in the reingest-transcript skill), which takes the summary from the compaction's
// instructions.
import type { EngineInterface, Register } from 'claude-code'

// The first characters of every summary pseudocompact.py writes (MARKER in extract.py).
const MARKER = '[pseudocompact] '
// A long transcript takes seconds to render. The timeout is ten minutes, the longest the engine
// lets a process run.
const RENDER_TIMEOUT_MS = 600_000

// pseudocompact.py's answer to the command; its `kind` says what this module does with it.
// pseudocompact.py parses the user's words and defines the options and their help; this module
// passes the words on unchanged.
type Report = { ok: boolean; kind: 'help' | 'refused' | 'dry-run' | 'agent' | 'compact'; message: string; done?: string }

// The room: the most tokens the rendering may take. It is the auto-compaction threshold (the
// context window when auto-compaction is off) less what stays when the messages go: the system
// prompt, tools, memory files and the rest. Undefined when the session's usage does not include
// a breakdown.
async function room($: EngineInterface): Promise<number | undefined> {
  const { context } = await $.session.usage({ breakdown: 'summary' })
  const breakdown = context.breakdown
  if (breakdown === undefined) return undefined
  const limit =
    breakdown.isAutoCompactEnabled && breakdown.autoCompactThreshold !== undefined
      ? breakdown.autoCompactThreshold
      : breakdown.rawMaxTokens
  const stays = breakdown.categories
    .filter(row => row.kind === 'used' && row.name !== 'Messages')
    .reduce((sum, row) => sum + row.tokens, 0)
  return Math.max(0, limit - stays)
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
// went: a transcript row that the user sees and the model does not read.
async function compact($: EngineInterface, summary: string, done: string): Promise<void> {
  let outcome: string
  try {
    const result = await $.session.compact({ instructions: summary })
    outcome =
      result.skip !== undefined
        ? `Not pseudocompacted: ${result.skip}`
        : result.messages.some(row => row.text === summary)
          ? done
          : 'The context was compacted, but not with the rendering: a plugin answered the compaction with messages of its own.'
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
      description: 'Replace the context with a rendering of this conversation; --help lists the options',
      argumentHint: '[--dry-run] [--truncate] [--agent ID] [--help]',
    })
    return next(e)
  })

  on('command.run', { command: 'pseudocompact' }, async ($, e) => {
    const budget = await room($)
    const argv = [
      'python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, await $.session.id(),
      `--command=${e.args}`, `--answerer=${(await answererLoaded($)) ? 'yes' : 'no'}`,
      ...(budget === undefined ? [] : ['--budget', String(budget)]),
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
    if (report.kind !== 'compact' || !report.ok) return { text: report.message }
    if (run.isStdoutTruncated) {
      return { text: 'Not pseudocompacted: the rendering is longer than the 4 MiB of output that Claude Code returns from a process run.' }
    }
    // The engine compacts between turns only, and the command holds the turn until it answers,
    // so a timer starts the compaction after the command has answered.
    const summary = run.stdout.slice(cut + 1).trimEnd()
    $.clock.after(0, () => void compact($, summary, report.done ?? report.message))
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
