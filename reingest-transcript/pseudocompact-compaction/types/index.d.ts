/**
 * What the pseudocompact-compaction plugin adds to `$`. The pseudocompact plugin's /pseudocompact
 * calls `marker()` before each run to check that this plugin is loaded.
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
