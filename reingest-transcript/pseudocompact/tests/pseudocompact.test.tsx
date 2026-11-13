import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const SUMMARY = '[pseudocompact] /pseudocompact replaced the context: interval 1 of 1.\n{"r":"head","pseudocompact":"reingest","holds":["u1"]}\n{"r":"user","t":"hello"}'
const REPORT = { ok: true, dry_run: false, message: 'The context now holds interval 1 of 1.' }

// The command as the person types it at the prompt.
const typed = (args: string) => ({
  command: 'pseudocompact',
  args,
  origin: { kind: 'composer' as const },
  presentation: { isFullscreen: false, columns: 120 },
})

// What the engine answers beneath the plugin: the session, a usage breakdown with 200k before
// auto-compaction of which 30k stay, and a pseudocompact.py run that prints `stdout`.
function engine(on: On, stdout: string, runs: string[][], answerer = true) {
  // The companion plugin's noun, which /pseudocompact checks for before it compacts.
  if (answerer) {
    on('engine.create', async ($, e, next) => {
      const beneath = await next(e)
      return { ...beneath, pseudocompactCompaction: { marker: () => Promise.resolve('[pseudocompact] ') } }
    })
  }
  on('command.register', () => ({ value: { command: 'pseudocompact' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 'session-1' }))
  on('ui.status', () => ({ value: undefined }))
  on('session.usage', () => ({
    value: {
      startedAt: 0,
      rateLimits: [],
      context: {
        window: 1_000_000,
        breakdown: {
          categories: [
            { name: 'System prompt', tokens: 20_000, color: 'x', isDeferred: false, kind: 'used' },
            { name: 'System tools', tokens: 10_000, color: 'x', isDeferred: false, kind: 'used' },
            { name: 'Messages', tokens: 150_000, color: 'x', isDeferred: false, kind: 'used' },
            { name: 'Free space', tokens: 20_000, color: 'x', isDeferred: false, kind: 'free' },
          ],
          totalTokens: 180_000,
          maxTokens: 230_000,
          rawMaxTokens: 230_000,
          autocompactSource: 'model-default',
          percentage: 78,
          gridRows: [],
          model: 'test',
          memoryFiles: [],
          mcpTools: [],
          agents: [],
          autoCompactThreshold: 200_000,
          isAutoCompactEnabled: true,
          apiUsage: null,
        },
      },
    },
  }))
  // pseudocompact.py prints its report alone on a dry run.
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    const dry = e.argv.includes('--dry-run')
    return {
      value: {
        exitCode: 0,
        stdout: dry ? `${JSON.stringify({ ...REPORT, dry_run: true })}\n` : stdout,
        stderr: '',
        isStdoutTruncated: false,
        isStderrTruncated: false,
      },
    }
  })
}

test('an option /pseudocompact does not know is refused with its usage', async ($, on) => {
  const runs: string[][] = []
  engine(on, '', runs)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const { text } = await $.command.run(typed('--everything'))
  expect(text).toContain('--everything is not an option of /pseudocompact.')
  expect(text).toContain('Usage: /pseudocompact')
  const truncate = await $.command.run(typed('--truncate --topics user'))
  expect(truncate.text).toContain('--truncate renders nothing')
  expect(runs).toEqual([])
})

test('after answering it compacts with the rendering as the instructions', async ($, on) => {
  const runs: string[][] = []
  engine(on, `${JSON.stringify(REPORT)}\n${SUMMARY}\n`, runs)
  const clock = mock.clock(on)
  // Beneath the plugin, the companion's answer: the instructions as the whole conversation.
  const asked: (string | undefined)[] = []
  on('session.compact', (_, e) => {
    asked.push(e.instructions)
    return { messages: [{ role: 'user', text: e.instructions ?? '', toolUses: [] }] }
  })
  const notices: string[] = []
  on('session.append', (_, e, next) => {
    const block = e.message.content[0]
    notices.push(block !== undefined && 'text' in block ? String(block.text) : '')
    return next(e)
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const { text } = await $.command.run(typed('--topics=user,assistant --last 2'))
  expect(text).toBe('The rendering is ready; the context is replaced with it next.')
  await clock.advance(1)
  expect(asked).toEqual([SUMMARY])
  expect(notices).toEqual([`Pseudocompacted. ${REPORT.message}`])
  const argv = runs[0] ?? []
  expect(argv.slice(4)).toEqual(['session-1', '--topics', 'user,assistant', '--last', '2', '--budget', '170000'])
  expect(argv[3]).toMatch(/\/pseudocompact\.py$/)
})

test('without the companion plugin it compacts nothing', async ($, on) => {
  const runs: string[][] = []
  engine(on, `${JSON.stringify(REPORT)}\n${SUMMARY}\n`, runs, false)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const { text } = await $.command.run(typed(''))
  expect(text).toContain('the pseudocompact-compaction plugin')
  expect(text).toContain('is not loaded')
  expect(runs).toEqual([])
  const dry = await $.command.run(typed('--dry-run'))
  expect(dry.text).toBe(`Dry run, nothing compacted. ${REPORT.message}`)
})

test('a refused or dry rendering compacts nothing', async ($, on) => {
  const refused = { ok: false, message: 'The rendering comes to ~640k tokens. --last 9 fits.' }
  engine(on, `${JSON.stringify(refused)}\n`, [])
  let coreRan = 0
  on('session.compact', () => {
    coreRan++
    return { skip: 'test' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const { text } = await $.command.run(typed(''))
  expect(text).toBe(`Not pseudocompacted. ${refused.message}`)
  expect(coreRan).toBe(0)
})

test('the rendering draws as its first line and the number of records after it', async ($, on) => {
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>{(e.props as { text: string }).text}</Text>
  })
  for (const surface of ['terminal', 'desktop'] as const) {
    for (const isExpanded of [false, true]) {
      const ui = await $.ui.mount({
        plugin: 'pseudocompact',
        surface,
        component: 'UserMessage',
        requestId: 'm1',
        props: { text: SUMMARY, origin: { kind: 'unclassified' }, isExpanded },
      })
      const row = await ui.find({ type: 'Text' })
      expect(row?.text).toBe(`${SUMMARY.slice(0, SUMMARY.indexOf('\n'))} (1 record follows)`)
      await ui.unmount()
    }
  }
})

test('--agent writes into a subagent transcript and compacts nothing here', async ($, on) => {
  const runs: string[][] = []
  const written = { ok: true, dry_run: false, message: 'The context now holds interval 1 of 1. Written: 2 records.' }
  engine(on, `${JSON.stringify(written)}\n`, runs, false)
  let coreRan = 0
  on('session.compact', () => {
    coreRan++
    return { skip: 'test' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const { text } = await $.command.run(typed('--agent a1234 --keep-fork-point'))
  expect(text).toBe(`Pseudocompacted agent a1234. ${written.message}`)
  expect(runs[0]?.slice(4)).toEqual(['session-1', '--write', '--json', '--agent', 'a1234', '--keep-fork-point'])
  expect(coreRan).toBe(0)
  const lone = await $.command.run(typed('--keep-fork-point'))
  expect(lone.text).toContain('--keep-fork-point goes with --agent.')
})
