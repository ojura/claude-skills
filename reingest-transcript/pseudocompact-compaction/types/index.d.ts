/**
 * What the pseudocompact-compaction plugin adds to `$`: the sign that it is loaded, which the
 * reingest-transcript plugin's /pseudocompact checks before it starts a compaction.
 */
export type PseudocompactCompaction = {
  /**
   * The first characters of the instructions of a compaction this plugin answers: a summary
   * that pseudocompact.py wrote, whose second line is its head record.
   */
  marker: () => Promise<string>
}

declare module 'claude-code' {
  interface EngineInterface {
    pseudocompactCompaction: PseudocompactCompaction
  }
}
