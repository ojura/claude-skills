// /pseudocompact replaces the context with what pseudocompact.py renders from the transcript, or
// with --truncate a notice, through the engine's own compaction: the session keeps running, and
// the transcript keeps the whole history behind the compact_boundary the engine writes.
//
// A plugin's hooks never answer an event its own code raised, so the compaction this plugin
// starts is answered by its companion plugin, pseudocompact-compaction (the folder beside this
// one in the reingest-transcript skill), which takes the summary from the compaction's
// instructions.
import type { EngineInterface, Register } from 'claude-code'

// The first characters of every summary pseudocompact.py writes (MARKER in extract.py).
const MARKER = '[pseudocompact] '
const OPTIONS = '[--agent ID [--keep-fork-point]] [--truncate] [--topics LIST] [--intervals LIST] [--last N] [--cap N] [--meta stub|drop|keep] [--dry-run]'
// The options that take a value and shape the rendering, which --truncate skips.
const VALUED = ['--topics', '--intervals', '--last', '--cap', '--meta']
// A long transcript takes seconds to render; the ten minutes a process run may take at most.
const RENDER_TIMEOUT_MS = 600_000

type Report = { ok: boolean; dry_run?: boolean; message: string }

// The command's words as pseudocompact.py's options, or what is wrong with them. Values
// themselves are checked by pseudocompact.py.
function helperArgs(args: string): { argv: string[]; truncate: boolean; agent?: string } | { error: string } {
  const words = args.split(/\s+/).filter(word => word !== '')
  const argv: string[] = []
  let truncate = false
  let agent: string | undefined
  for (let n = 0; n < words.length; n++) {
    const word = words[n] ?? ''
    const eq = word.indexOf('=')
    const flag = eq < 0 ? word : word.slice(0, eq)
    if (flag === '--truncate' || flag === '--dry-run' || flag === '--keep-fork-point') {
      if (eq >= 0) return { error: `${flag} takes no value.` }
      argv.push(flag)
      truncate ||= flag === '--truncate'
      continue
    }
    if (flag === '--agent') {
      const value = eq >= 0 ? word.slice(eq + 1) : words[++n]
      if (value === undefined || value === '' || value.startsWith('--')) return { error: '--agent needs an agent id.' }
      agent = value
      continue
    }
    if (VALUED.includes(flag)) {
      const value = eq >= 0 ? word.slice(eq + 1) : words[++n]
      if (value === undefined || value === '' || value.startsWith('--')) {
        return { error: `${flag} needs a value.` }
      }
      argv.push(flag, value)
      continue
    }
    return { error: `${word} is not an option of /pseudocompact.` }
  }
  if (truncate && argv.some(arg => VALUED.includes(arg))) {
    return { error: '--truncate renders nothing, so it takes no --topics, --intervals, --last, --cap or --meta.' }
  }
  if (agent === undefined && argv.includes('--keep-fork-point')) return { error: '--keep-fork-point goes with --agent.' }
  return agent === undefined ? { argv, truncate } : { argv, truncate, agent }
}

// The tokens the rendering may take: the auto-compaction threshold (the window when
// auto-compaction is off) less what stays when the messages go, the system prompt, tools,
// memory files and the rest. Undefined when the session gives no breakdown.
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

// The noun the companion plugin adds to `$` (its contract is pseudocompact-compaction/types).
// Written as a cast, not a dependency, so that /pseudocompact still loads, says what is missing
// and does dry runs when the companion is not there.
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

// Compacts the conversation with `summary` as its instructions, which the companion plugin
// answers with the summary as the whole conversation, then says how that went in a notice: a
// transcript row the person sees and the model does not read.
async function compact($: EngineInterface, summary: string, message: string): Promise<void> {
  let outcome: string
  try {
    const result = await $.session.compact({ instructions: summary })
    outcome =
      result.skip !== undefined
        ? `Not pseudocompacted: ${result.skip}`
        : result.messages.some(row => row.text === summary)
          ? `Pseudocompacted. ${message}`
          : 'The context was compacted, but not with the rendering: a plugin answered the compaction with messages of its own.'
  } catch (error) {
    outcome = `Not pseudocompacted: ${reason(error)}`
  }
  await $.session
    .append({ message: { type: 'system', content: [{ type: 'text', text: outcome }] } })
    .catch(() => $.ui.toast(outcome))
}

// A subagent of this session that is not running: pseudocompact.py writes the pseudocompaction
// into its sidechain transcript, and the next SendMessage to it resumes it from there, with
// the same agent id.
async function pseudocompactAgent($: EngineInterface, agent: string, options: string[]): Promise<{ text: string }> {
  const argv = ['python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, await $.session.id(), '--write', '--json', '--agent', agent, ...options]
  $.ui.status(`pseudocompact: rendering agent ${agent}`)
  let run
  try {
    run = await $.process.run(argv, { timeoutMs: RENDER_TIMEOUT_MS })
  } catch (error) {
    return { text: `Not pseudocompacted: pseudocompact.py did not run (${reason(error)}).` }
  } finally {
    $.ui.status(undefined)
  }
  try {
    const report = JSON.parse(run.stdout.split('\n', 1)[0] ?? '') as Report
    return { text: report.ok ? (report.dry_run === true ? `Dry run, nothing written. ${report.message}` : `Pseudocompacted agent ${agent}. ${report.message}`) : `Not pseudocompacted. ${report.message}` }
  } catch {
    return { text: `Not pseudocompacted: pseudocompact.py exited with ${run.exitCode} and printed no report.\n${run.stderr.trim()}` }
  }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'pseudocompact',
      description:
        'Replace the context with a rendering of the transcript, or with --truncate a notice; the transcript keeps the whole history',
      argumentHint: OPTIONS,
    })
    return next(e)
  })

  on('command.run', { command: 'pseudocompact' }, async ($, e) => {
    const parsed = helperArgs(e.args)
    if ('error' in parsed) return { text: `${parsed.error}\nUsage: /pseudocompact ${OPTIONS}` }
    if (parsed.agent !== undefined) return pseudocompactAgent($, parsed.agent, parsed.argv)
    const dryRun = parsed.argv.includes('--dry-run')
    if (!dryRun && !(await answererLoaded($))) {
      return {
        text: 'Not pseudocompacted: the pseudocompact-compaction plugin, which answers the compaction with the rendering, is not loaded. It is the pseudocompact-compaction folder of the reingest-transcript skill; link that folder into ~/.claude/skills as pseudocompact-compaction.',
      }
    }
    const argv = ['python3', '-P', '-B', `${$.plugin.root}/pseudocompact.py`, await $.session.id(), ...parsed.argv]
    if (!parsed.truncate) {
      const budget = await room($)
      if (budget !== undefined) argv.push('--budget', String(budget))
    }

    $.ui.status('pseudocompact: rendering the transcript')
    let run
    try {
      run = await $.process.run(argv, { timeoutMs: RENDER_TIMEOUT_MS })
    } catch (error) {
      return { text: `Not pseudocompacted: pseudocompact.py did not run (${reason(error)}).` }
    } finally {
      $.ui.status(undefined)
    }
    const cut = run.stdout.indexOf('\n')
    let report: Report
    try {
      report = JSON.parse(cut < 0 ? run.stdout : run.stdout.slice(0, cut)) as Report
    } catch {
      return {
        text: `Not pseudocompacted: pseudocompact.py exited with ${run.exitCode} and printed no report.\n${run.stderr.trim()}`,
      }
    }
    if (!report.ok) return { text: `Not pseudocompacted. ${report.message}` }
    if (report.dry_run === true) return { text: `Dry run, nothing compacted. ${report.message}` }
    if (run.isStdoutTruncated) {
      return { text: 'Not pseudocompacted: the rendering is longer than the 4 MiB a process run hands back.' }
    }

    // The engine compacts between turns only, and the command holds the turn until it answers,
    // so the compaction starts from a timer once the answer is in.
    const summary = run.stdout.slice(cut + 1).trimEnd()
    $.clock.after(0, () => void compact($, summary, report.message))
    return { text: 'The rendering is ready; the context is replaced with it next.' }
  }).catch(() => ({ text: 'Not pseudocompacted: the /pseudocompact hook failed before it compacted anything.' }))

  // The rendering is one long user message, which the engine draws in full like a typed prompt
  // (its isExpanded is true in every view). The row shows its first line, which says what it
  // holds; the model reads all of it, and the transcript keeps it. The summary is stored with no
  // origin, which the engine draws as `unclassified`, so typed prompts never reach this hook.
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
