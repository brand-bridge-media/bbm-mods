import type { Register } from 'claude-code'

import type { HookOut } from './py'
import { blockReason, contextOf, decisionOf, parseOut, resultText, runArgs, toastText, toolPayload } from './py'

// Why (LCH-528, operator preference: name chats by ticket): a hook cannot read the title, so it puts
// the rule in front of the model at the two moments it matters: the start, and the moment a ticket
// key first exists (a new bbm-work, bbm-health-issues or bbm issue; keys WORK/HEALTH/BBM, bbm-work #2911). Text and tests: ./session-title-nudge.py.
// --- $ helpers. They live in this file because the plugin validator follows $ only into functions
// declared in the hook's own file (claude-code 2.1.292); ./py.ts stays pure.
async function runCheck($: any, script: string, payload: unknown): Promise<HookOut | undefined> {
  try {
    const { argv, init } = runArgs($.plugin.root, script, payload)
    return parseOut(await $.process.run(argv, init))
  } catch {
    return undefined
  }
}

function toast($: any, text: string): void {
  try { $.ui.toast(toastText(text)) } catch { /* a toast never changes a verdict */ }
}

// Deny and ask are toasted for the operator; a warning is not.
function preToolUse($: any, v: HookOut | undefined) {
  const d = decisionOf(v)
  if (d && 'deny' in d) toast($, d.deny)
  if (d && 'ask' in d) toast($, d.ask)
  return d
}

function blockOf($: any, v: HookOut | undefined): string | undefined {
  const r = blockReason(v)
  if (r) toast($, r)
  return r
}

export const register: Register = on => {
  on('classic.SessionStart', async ($, e, next) => {
    const ran = await next(e)
    const note = contextOf(await runCheck($, 'session-title-nudge.py', { hook_event_name: 'SessionStart' }))
    return note ? { ...ran, additionalContext: [...(ran.additionalContext ?? []), note] } : ran
  }).catch(($, e, next) => next(e))

  // bbm-work #2911: a new issue (GitHub MCP issue_write create, or a gh api POST) on bbm-work, bbm-health-issues or bbm.
  // Bash is prefiltered here so ordinary shell commands never start the Python check.
  on('tool.call', { tool: /^(Bash|mcp__(github|GitHub\w*)__issue_write)$/i }, async ($, e, next) => {
    const { tool = '', tool_use_id: _id, ...input } = e as any
    if (tool === 'Bash' && !/brand-bridge-media\/(bbm-work|bbm-health-issues|bbm)\/issues/.test(String(input.command ?? ''))) return next(e)
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    const note = contextOf(await runCheck($, 'session-title-nudge.py',
      { hook_event_name: 'PostToolUse', tool_name: String(tool), tool_input: input, tool_response: resultText(ran) }))
    return note ? { ...ran, context: [...(ran.context ?? []), note] } : ran
  // Fail open: a bug in the mod must never stop a tool call or a turn (runCheck already fails open).
  }).catch(($, e, next) => next(e))
}
