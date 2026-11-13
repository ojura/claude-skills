// Answers the compactions that the pseudocompact plugin's /pseudocompact starts. A plugin's
// hooks never answer an event that its own code raised, so /pseudocompact cannot answer the
// compaction it starts. This plugin does: the compaction's instructions are the /pseudocompact
// summary, and it returns them as the whole conversation, without running the summarizer.
import type { Register } from 'claude-code'
import type { PseudocompactCompaction } from '../types'

// The first characters of a summary pseudocompact.py writes (MARKER in extract.py).
const MARKER = '[pseudocompact] '

// Whether `text` is a pseudocompact summary: the marker, then a head record on the second line.
function isSummary(text: string | undefined): text is string {
  if (text === undefined || !text.startsWith(MARKER)) return false
  try {
    const head = JSON.parse(text.split('\n', 2)[1] ?? '') as { r?: unknown; pseudocompact?: unknown }
    return head.r === 'head' && (head.pseudocompact === 'reingest' || head.pseudocompact === 'truncate')
  } catch {
    return false
  }
}

function answering(): PseudocompactCompaction {
  return { marker: () => Promise.resolve(MARKER) }
}

export const register: Register = on => {
  on('engine.create', async ($, e, next) => {
    const beneath = await next(e)
    return { ...beneath, pseudocompactCompaction: answering() }
  })

  on('session.compact', ($, e, next) =>
    e.agentId === undefined && isSummary(e.instructions)
      ? { messages: [{ role: 'user', text: e.instructions, toolUses: [] }] }
      : next(e),
  ).catch(($, e, next) =>
    next.called || !isSummary(e.instructions)
      ? next(e)
      : { skip: 'the pseudocompact-compaction hook failed before it could hand over the summary' },
  )
}
