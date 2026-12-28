import type { Register } from 'claude-code'

import type { HookOut } from './py'
import { decisionOf, parseOut, runArgs, toastText, toolPayload } from './py'

// Why (bbm-work #3271): the operator approves a sensitive change in chat only after the seven-row panel that explains
// it. What counts as a panel, the two moments, every reason and the tests are in ./t2-panel-guard.py; the mode and the
// review date are in ./mode.json. This file only decides which calls are worth a look and fetches the thread.
//
// Fail open everywhere: an unreadable source, a slow check or a crash lets the call through.
const SCRIPT = 't2-panel-guard.py'
const TOOLS = /^(Bash|mcp__hearthbot__request_decision|mcp__.*(workflow|actions|dispatch).*)$/i
// Almost every Bash call stops here, before any process starts.
const WORTH_A_LOOK = /approve|t2-claude-review|\/dispatches|"action\\?"/i
const PAGE_SIZE = 20 // the most read_thread returns with whole messages
const MAX_PAGES = 5

type Look = HookOut & { need_thread?: boolean; since?: number | null }

async function check($: any, payload: unknown): Promise<Look | undefined> {
  const { argv, init } = runArgs($.plugin.root, SCRIPT, payload)
  return parseOut(await $.process.run(argv, { ...init, timeoutMs: 30_000 })) // it may ask GitHub three times
}

// This thread's messages, newest first, back to `since`. null = could not be read, which is never "no panel".
async function readThread($: any, since?: number | null): Promise<{ pages: string[]; more: boolean } | null> {
  const pages: string[] = []
  let cursor: string | undefined
  try {
    for (let i = 0; i < MAX_PAGES; i++) {
      const out = await $.mcp.call('hearthbot', 'read_thread', { full_bodies: true, limit: PAGE_SIZE, ...(cursor ? { cursor } : {}) })
      const c = out?.result?.content ?? out?.content
      const text = Array.isArray(c) ? c.map((b: any) => String(b?.text ?? '')).join('\n') : typeof out?.result === 'string' ? out.result : out?.text
      if (!out || out.deny || out.isError || typeof text !== 'string') return null
      pages.push(text)
      cursor = text.match(/"cursor"\s*:\s*"([^"]+)"/)?.[1]
      if (!/"has_more"\s*:\s*true/.test(text)) return { pages, more: false }
      const times = [...text.matchAll(/"created_at"\s*:\s*"([^"]+)"/g)].map(m => Date.parse(m[1]!) / 1000)
      if (!cursor || (since && Math.min(...times) < since)) break
    }
    return { pages, more: true }
  } catch { return null }
}

export const register: Register = on => {
  on('classic.PreToolUse', { tool: TOOLS }, async ($, e, next) => {
    const payload = toolPayload(e as any)
    if (!WORTH_A_LOOK.test(JSON.stringify(payload.tool_input))) return next(e)
    let d: ReturnType<typeof decisionOf>
    try {
      let v = await check($, payload)
      if (v?.need_thread) v = await check($, { ...payload, thread: await readThread($, v.since) })
      d = decisionOf(v)
    } catch { /* fail open */ }
    if (!d) return next(e)
    const said = 'deny' in d ? d.deny : 'additionalContext' in d ? d.additionalContext[0]! : ''
    try { $.ui.toast(toastText(said)) } catch { /* a toast never changes a verdict */ }
    if (!('additionalContext' in d)) return d
    // Shadow, or something could not be read: the call runs and the note rides along.
    const ran = await next(e)
    return { ...ran, additionalContext: [...((ran as any).additionalContext ?? []), ...d.additionalContext] }
  }).catch(($, e, next) => next(e))
}
