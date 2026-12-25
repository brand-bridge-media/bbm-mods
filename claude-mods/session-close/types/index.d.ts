// What the session has touched, learned only from tool calls actually observed.
export type Ledger = {
  turns: number
  // Turn number of the last nudge, so a nudge repeats only after a quiet stretch.
  lastNudgeTurn: number
  // Issue keys (WORK-n, HEALTH-n, BBM-n) the session worked on: edited, or named by its branch / commit / PR.
  served: string[]
  // Issue keys that got a comment, through the GitHub connector or `gh api`.
  commented: string[]
  // Non-trivial-work signals: Webflow writes, merged PRs, commits, PRs opened.
  webflowWrites: number
  prsMerged: number
  commits: number
  prsOpened: number
  // INSERTs into knowledge_memories that succeeded.
  ingests: number
  // `[mod:<name>]` messages seen on tool results and toasts, as "name: reason" (newest last, capped).
  modActions: string[]
  // Turn number of the last wrap-up that listed the mod actions with nothing else unmet.
  lastModListTurn: number
}

declare module 'claude-code' {
  interface PluginState {
    'session-close': { ledger: Ledger }
  }
}
