import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import { inShadow, judge, readsOf, shadowOf } from './logic'

// Why (LC-2141): see ./logic.ts. Comment reads are recorded per session in an atom; a write to a tracker issue
// with no recorded read is refused (a note while in shadow), and the text is toasted so the operator sees it.
const reads = atom({ plugin: 'issue-read-before-write', key: 'reads' } as const, [] as string[])


function say($: any, text: string): string {
  try { $.ui.toast(text.slice(0, 200)) } catch { /* a toast never changes a verdict */ }
  return text
}

async function nowMs($: any): Promise<number> {
  try { const v = await $.clock.now(); if (typeof v === 'number' && v > 0) return v } catch { /* no clock */ }
  return Date.now()
}

export const register: Register = on => {
  on('tool.call', { tool: /^(Bash|mcp__(github|GitHub\w*)__\w+)$/i }, async ($, ev, next) => {
    const e = ev as unknown as Record<string, unknown>
    const tool = String(e.tool ?? '')
    // Cheap prefilter: a shell command that never calls gh api on an issue costs nothing.
    if (tool === 'Bash' && !/\bgh\s+api\b[\s\S]*\/issues\/\d/.test(String(e.command ?? ''))) return next(ev)
    const v = judge(tool, e, await read($, reads))
    let note: string | undefined
    if (v.kind === 'deny') {
      if (!inShadow(await nowMs($))) return { deny: say($, v.text) }
      note = say($, shadowOf(v.text))
    }
    const ran = await next(ev)
    try {
      const got = readsOf(tool, e)
      if (got.length && (ran as any)?.deny === undefined && !(ran as any)?.isError) {
        await update($, reads, list => [...new Set([...list, ...got])])
      }
    } catch { /* best effort: a missed recording only means a later write is refused with the fix */ }
    return (note ? { ...ran, context: [...((ran as any)?.context ?? []), note] } : ran) as any
  // Fail open: a bug here must never stop a tool call.
  }).catch(($, e, next) => next(e))
}
