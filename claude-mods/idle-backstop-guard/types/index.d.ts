/** The last verdict, for the operator to read back. OFF: owner-rule.json switched the rule off. */
export type Receipt = { at: number; verdict: 'PASS' | 'BLOCK' | 'NOT CHECKED' | 'OFF'; reason: string }

declare module 'claude-code' {
  interface PluginState {
    'idle-backstop-guard': { blocks: number; receipt: Receipt | null }
  }
}
