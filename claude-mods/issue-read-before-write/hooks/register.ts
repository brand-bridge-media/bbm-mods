import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import { inShadow, judge, readsOf, shadowOf, writesOf } from './logic'

// Why (LC-2141): see ./logic.ts. Comment reads are recorded per session in an atom; a write to a tracker issue
// with no recorded read is refused (a note while in shadow), and the text is toasted so the operator sees it.
const reads = atom({ plugin: 'issue-read-before-write', key: 'reads' } as const, [] as string[])

// A container restart empties $.state, not $.store (LC-2043), and a long thread was then told it had read "none". So the
// reads are also saved with this session's id; only a save by THIS session counts (same pattern as lch600-review-gate).
const STORE_KEY = 'reads'

// '' when the id cannot be read; an empty id never matches a save.
async function sessionIdOf($: any): Promise<string> {
  try { return String((await $.session.id()) ?? '') } catch { return '' }
}

// undefined when the store cannot be read, so the writer keeps the last good save instead of overwriting it.
async function savedReads($: any): Promise<string[] | undefined> {
  try {
    const sessionId = await sessionIdOf($)
    const s: any = sessionId ? await $.store.get(STORE_KEY) : undefined
    return s && s.sessionId === sessionId && Array.isArray(s.reads) ? s.reads.filter((r: unknown) => typeof r === 'string') : []
  } catch { return undefined }
}

async function save($: any): Promise<void> {
  try {
    const sessionId = await sessionIdOf($)
    if (sessionId) await $.store.set(STORE_KEY, { sessionId, reads: await read($, reads) })
  } catch { /* saving is a convenience: the live list still works */ }
}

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
    if (tool === 'Bash' && !/\bgh\s+api\b[\s\S]*\/issues\/[\d$]/.test(String(e.command ?? ''))) return next(ev)
    const got = readsOf(tool, e)
    if (got.length === 0 && writesOf(tool, e).writes.length === 0) return next(ev)
    const saved = await savedReads($)
    const v = judge(tool, e, [...new Set([...(await read($, reads)), ...(saved ?? [])])])
    let note: string | undefined
    if (v.kind === 'deny') {
      if (!inShadow(await nowMs($))) return { deny: say($, v.text) }
      note = say($, shadowOf(v.text))
    }
    const ran = await next(ev)
    try {
      if (got.length && (ran as any)?.deny === undefined && !(ran as any)?.isError) {
        await update($, reads, list => [...new Set([...(saved ?? []), ...list, ...got])])
        if (saved) await save($)
      }
    } catch { /* best effort: a missed recording only means a later write is refused with the fix */ }
    return (note ? { ...ran, context: [...((ran as any)?.context ?? []), note] } : ran) as any
  // Fail open: a bug here must never stop a tool call.
  }).catch(($, e, next) => next(e))
}
