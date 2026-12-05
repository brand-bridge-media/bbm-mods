import type { Register } from 'claude-code'

import type { HookOut } from './py'
import { blockReason, decisionOf, parseOut, runArgs, toastText, toolPayload } from './py'

// Why (LC-2771, operator decision 2026-12-05): only the track that owns a decision asks the operator for it;
// a track waiting on another says at most "Waiting on <track>: <what>". Project A relaying project B's
// decisions gave the operator every decision twice. The rule, the track list and the mode live in
// ./decision-owner-check.py, ./tracks.json and ./mode.json; this file only moves bytes.
// Ships in SHADOW: a note rides along with the reply (it still posts) and a terminal reply gets a toast.
// In enforce the check refuses once; an identical retry goes through, so a false positive never traps a session.
const SCRIPT = 'decision-owner-check.py'
const REPLY = /^mcp__hearthbot__(post_message|edit_message|request_decision)$/

async function runCheck($: any, payload: unknown): Promise<HookOut | undefined> {
  try {
    const { argv, init } = runArgs($.plugin.root, SCRIPT, payload)
    return parseOut(await $.process.run(argv, init))
  } catch {
    return undefined
  }
}

function toast($: any, text: string): void {
  try { $.ui.toast(toastText(text)) } catch { /* a toast never changes a verdict */ }
}

export const register: Register = on => {
  on('classic.PreToolUse', { tool: REPLY }, async ($, e, next) => {
    const d = decisionOf(await runCheck($, toolPayload(e as any)))
    if (d && 'deny' in d) { toast($, d.deny); return d }
    if (!d || !('additionalContext' in d)) return next(e)
    // Shadow: the reply posts; the note tells the session what the rule would have said.
    const ran = await next(e)
    return { ...ran, additionalContext: [...((ran as any).additionalContext ?? []), ...d.additionalContext] }
  // Fail open: a bug in the mod must never stop a tool call or a turn.
  }).catch(($, e, next) => next(e))

  on('classic.Stop', async ($, e, next) => {
    const v = await runCheck($, e)
    const reason = blockReason(v)
    if (reason) { toast($, reason); return { block: reason } }
    const note = (v as any)?.systemMessage
    if (typeof note === 'string' && note) toast($, note)
    return next(e)
  }).catch(($, e, next) => next(e))
}
