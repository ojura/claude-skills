import type { On, PromptAutocompleteInput, PromptAutocompleteResult } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const SUMMARY = '[pseudocompact] At 2026-11-13 22:35 the context was replaced with interval 1 of 1, rendered from the transcript.\n{"r":"head","pseudocompact":"reingest","holds":["u1"]}\n{"r":"user","t":"hello"}'
const COMPACT = { ok: true, kind: 'compact', message: 'The rendering is ready.', done: 'Pseudocompacted: interval 1 of 1.' }

// The command as the user types it at the prompt.
const typed = (args: string) => ({
  command: 'pseudocompact',
  args,
  origin: { kind: 'composer' as const },
  presentation: { isFullscreen: false, columns: 120 },
})

// An option table in the form `pseudocompact.py --options-json` prints, with one option of each
// kind of completion.
const TABLE = {
  options: [
    { flag: '--dry-run', value: null, what: 'show what the context would hold', complete: null },
    { flag: '--no-cut', value: null, what: 'add the rendering to the context', complete: null },
    { flag: '--agent', value: 'ID', what: 'pseudocompact ID', complete: { kind: 'agents', words: [] } },
    { flag: '--topics', value: 'LIST', what: 'what to render', complete: { kind: 'list', words: ['user', 'assistant', 'tool-calls', 'all'] } },
    { flag: '--intervals', value: 'LIST', what: 'which intervals', complete: { kind: 'list', words: ['missing', 'live', 'all'] } },
    { flag: '--last', value: 'N', what: 'keep only the newest N intervals', complete: null },
    { flag: '--meta', value: 'MODE', what: 'harness text', complete: { kind: 'words', words: ['stub', 'drop', 'keep'] } },
  ],
  help: ['--help', '-h', 'help'],
}

// The session's stopped agents, as `pseudocompact.py --agents-json` lists them.
const AGENTS = [
  { id: 'a1111111111111111', name: 'reviewer', description: 'review the parser' },
  { id: 'b2222222222222222', name: null, description: 'an agent whose id starts otherwise' },
]

// What the engine answers beneath the plugin: the session, a usage breakdown with an
// auto-compaction threshold of 200k tokens, of which the system prompt and tools take 30k and the
// whole context 180k, two agents, and a pseudocompact.py run that prints `stdout` (and the option
// table for --options-json, which is not recorded in `runs`).
function engine(on: On, stdout: string, runs: string[][], answerer = true) {
  // The companion plugin's noun, which /pseudocompact checks for.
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
  // The engine's own typeahead rows are not on this event, so beneath the plugins it answers none.
  on('prompt.autocomplete', () => ({ suggestions: [] }))
  on('process.run', (_, e) => {
    const listing = e.argv.includes('--options-json') || e.argv.includes('--agents-json')
    const out = e.argv.includes('--options-json')
      ? `${JSON.stringify(TABLE)}\n`
      : e.argv.includes('--agents-json')
        ? `${JSON.stringify(AGENTS)}\n`
        : stdout
    if (!listing) runs.push([...e.argv])
    return { value: { exitCode: 0, stdout: out, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
}

// The draft `text` with the caret at its end, as the prompt box hands it to the typeahead.
function draft(text: string): PromptAutocompleteInput {
  const token = /\S+$/.exec(text)?.[0] ?? ''
  return { text, cursor: text.length, token, start: text.length - token.length }
}

// Raises prompt.autocomplete as the prompt box does. The test kit has this call on its `$`, and
// its type file (2.1.323) does not declare it on the prompt noun.
type Autocomplete = { autocomplete: (input: PromptAutocompleteInput) => Promise<PromptAutocompleteResult> }
const autocomplete = (prompt: unknown, text: string) => (prompt as Autocomplete).autocomplete(draft(text))

for (const answerer of [true, false]) {
  test(`the words, the room and --answerer=${answerer ? 'yes' : 'no'} go to pseudocompact.py when the companion is ${answerer ? 'loaded' : 'missing'}`, async ($, on) => {
    const runs: string[][] = []
    engine(on, `${JSON.stringify({ ok: true, kind: 'help', message: 'the help' })}\n`, runs, answerer)
    await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

    await $.command.run(typed('--topics=user,assistant --last 2'))
    const argv = runs[0] ?? []
    expect(argv[3]).toMatch(/\/pseudocompact\.py$/)
    expect(argv.slice(4)).toEqual([
      'session-1', '--command=--topics=user,assistant --last 2', `--answerer=${answerer ? 'yes' : 'no'}`,
      '--budget', '170000', '--free', '20000', '--limit', '200000',
    ])
  })
}

for (const kind of ['help', 'refused', 'nothing', 'dry-run', 'agent']) {
  test(`${kind === 'agent' ? 'an' : 'a'} ${kind} answer is shown as pseudocompact.py words it, and does not start a compaction`, async ($, on) => {
    const answer = { ok: kind !== 'refused', kind, message: `the ${kind} text` }
    engine(on, `${JSON.stringify(answer)}\n`, [])
    let compacted = 0
    on('session.compact', () => {
      compacted++
      return { skip: 'test' }
    })
    await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

    const { text } = await $.command.run(typed('--whatever'))
    expect(text).toBe(`the ${kind} text`)
    expect(compacted).toBe(0)
  })
}

test('an answer of kind compact starts the compaction with the rendering once the command has answered', async ($, on) => {
  engine(on, `${JSON.stringify(COMPACT)}\n${SUMMARY}\n`, [])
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

  const { text } = await $.command.run(typed(''))
  expect(text).toBe(COMPACT.message)
  await clock.advance(1)
  expect(asked).toEqual([SUMMARY])
  expect(notices).toEqual([COMPACT.done])
})

test('an answer of kind reingest adds the rendering to the context and compacts nothing', async ($, on) => {
  const answer = { ok: true, kind: 'reingest', message: 'Reingested: the context now also holds interval 1 of 2, ~1k tokens.' }
  const added = SUMMARY.replace('the context was replaced with interval 1 of 1', '/pseudocompact --no-cut added interval 1 of 2 to the context')
  engine(on, `${JSON.stringify(answer)}\n${added}\n`, [])
  let compacted = 0
  on('session.compact', () => {
    compacted++
    return { skip: 'test' }
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  const result = await $.command.run(typed('--no-cut'))
  expect(result.text).toBe(answer.message)
  expect(result.context).toEqual([added])
  expect(compacted).toBe(0)
})

test('the typeahead completes every option and the values that have a known set', async ($, on) => {
  engine(on, `${JSON.stringify({ ok: true, kind: 'help', message: 'the help' })}\n`, [])
  mock.clock(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  const texts = async (text: string) => (await autocomplete($.prompt, text)).suggestions.map(row => row.text)

  // Every option starts with "--", and an option already given is not offered again.
  expect(await texts('/pseudocompact --')).toEqual([...TABLE.options.map(option => option.flag), '--help'])
  expect(await texts('/pseudocompact --d')).toEqual(['--dry-run'])
  expect(await texts('/pseudocompact --no-cut --n')).toEqual([])
  expect(await texts('/pseudocompact --h')).toEqual(['--help'])
  // A value after the option, or after its "=".
  expect(await texts('/pseudocompact --meta s')).toEqual(['stub'])
  expect(await texts('/pseudocompact --meta=k')).toEqual(['--meta=keep'])
  expect(await texts('/pseudocompact --intervals m')).toEqual(['missing'])
  // A list completes its last item and leaves out the items already in it.
  expect(await texts('/pseudocompact --topics user,a')).toEqual(['user,assistant', 'user,all'])
  expect(await texts('/pseudocompact --topics=user,t')).toEqual(['--topics=user,tool-calls'])
  // --agent offers the session's stopped agents whose id or name starts with what is typed.
  const agents = (await autocomplete($.prompt, '/pseudocompact --agent a')).suggestions
  expect(agents.map(row => [row.text, row.label])).toEqual([['a1111111111111111', 'a1111111111111111 (reviewer)']])
  expect(await texts('/pseudocompact --agent=r')).toEqual(['--agent=a1111111111111111'])
  // A value without a known set, and any other draft, get no rows of this plugin.
  expect(await texts('/pseudocompact --last 2')).toEqual([])
  expect(await texts('/model --d')).toEqual([])
  expect(await texts('/pseudocompacted --d')).toEqual([])
})

test('a skipped compaction says so in the notice', async ($, on) => {
  engine(on, `${JSON.stringify(COMPACT)}\n${SUMMARY}\n`, [])
  const clock = mock.clock(on)
  on('session.compact', () => ({ skip: 'a hook said no' }))
  const notices: string[] = []
  on('session.append', (_, e, next) => {
    const block = e.message.content[0]
    notices.push(block !== undefined && 'text' in block ? String(block.text) : '')
    return next(e)
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  await $.command.run(typed(''))
  await clock.advance(1)
  expect(notices).toEqual(['Not pseudocompacted: a hook said no'])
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

test('the output row draws each line, with field labels and option names in text nodes of their own', async ($, on) => {
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>engine</Text>
  })
  const text = 'pseudocompact: Dry run, nothing changed: the context would hold interval 1 of 1, ~1k tokens.\n  topics      user, assistant\n  left out    interval 2, by --last 1\n\n  --dry-run   show what the context would hold\n  10  compaction (auto)  11-01 22:56  11-03 03:36  ~153k tok  rendered'
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({
      plugin: 'pseudocompact',
      surface,
      component: 'CommandOutput',
      requestId: 'c1',
      props: { command: 'pseudocompact', args: '--dry-run', text, isErrored: false },
    })
    expect((await ui.find({ type: 'Text', text: /^topics$/ }))?.text).toBe('topics')
    expect((await ui.find({ type: 'Text', text: /^left out$/ }))?.text).toBe('left out')
    expect((await ui.find({ type: 'Text', text: /^--dry-run$/ }))?.text).toBe('--dry-run')
    expect(await ui.find({ type: 'Text', text: /^engine$/ })).toBeUndefined()
    // A table row is not a field, though its interval number sits where a label would.
    expect(await ui.find({ type: 'Text', text: /^10$/ })).toBeUndefined()
    expect((await ui.find({ type: 'Text', text: /^Dry run/ }))?.text).toMatch(/^Dry run, nothing changed/)
    await ui.unmount()
  }
  const errored = await $.ui.mount({
    plugin: 'pseudocompact',
    surface: 'terminal',
    component: 'CommandOutput',
    requestId: 'c2',
    props: { command: 'pseudocompact', args: '', text: 'boom', isErrored: true },
  })
  expect((await errored.find({ type: 'Text', text: /^engine$/ }))?.text).toBe('engine')
  await errored.unmount()
})
