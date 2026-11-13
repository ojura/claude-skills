import { expect, test } from 'claude-code/testing'

const SUMMARY = '[pseudocompact] At 2026-11-13 22:35 the context was replaced with interval 1 of 1, rendered from the transcript.\n{"r":"head","pseudocompact":"reingest","holds":["u1"]}\n{"r":"user","t":"hello"}'

test('a compaction whose instructions are a summary takes the summary as the conversation', async ($, on) => {
  let coreRan = 0
  on('session.compact', () => {
    coreRan++
    return { messages: [{ role: 'user', text: 'the engine summary', toolUses: [] }] }
  })

  const result = await $.session.compact({ trigger: 'plugin', messages: [], instructions: SUMMARY })
  expect(result.messages?.map(row => row.text)).toEqual([SUMMARY])
  expect(coreRan).toBe(0)
})

test('any other compaction goes on to the engine', async ($, on) => {
  on('session.compact', () => ({ messages: [{ role: 'user', text: 'the engine summary', toolUses: [] }] }))

  for (const instructions of ['keep the plan', '[pseudocompact] no head on the second line\nplain', undefined]) {
    const result = await $.session.compact({
      trigger: 'manual',
      messages: [],
      ...(instructions === undefined ? {} : { instructions }),
    })
    expect(result.messages?.[0]?.text).toBe('the engine summary')
  }
})
