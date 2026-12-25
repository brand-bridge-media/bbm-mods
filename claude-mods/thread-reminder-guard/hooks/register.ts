import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

// Why (bbm-work #3154): a thread that sleeps until a later day must show it under "Reminder set". Every decision,
// its reasons and its tests are in ./thread-reminder-guard.py; the mode and review date are in ./mode.json. This file
// reads the server (this session, the project's threads, the scheduled tasks), asks the check, and acts.
//
// Fail open everywhere: an unreadable source or a crash lets the call and the turn through.
const OWN = '[mod:thread-reminder-guard]'
const REMOTE = 'claude-code-remote'
const SCHEDULES = /^mcp__.*__(send_later|create_trigger|update_trigger)$/
const SILENT_END = /^mcp__hearthbot__no_reply_needed$/
const MAX_PAGES = 5
const MAX_SEEN = 50

const seen = atom({ plugin: 'thread-reminder-guard', key: 'seen' } as const, [] as string[])

type Verdict = { verdict: string; reason: string; key: string; block: string | null; advice: string | null }

function textOf(out: any): string | null {
  if (!out || out.deny || out.isError) return null
  const c = out.result?.content ?? out.content
  if (Array.isArray(c)) return c.map((b: any) => String(b?.text ?? '')).join('\n')
  return typeof out.result === 'string' ? out.result : typeof out.text === 'string' ? out.text : null
}

async function ask($: any, server: string, tool: string, args: Record<string, unknown>): Promise<string | null> {
  try { return textOf(await $.mcp.call(server, tool, args)) } catch { return null }
}

// Pages are filtered after they are cut, so a short or empty page can still have more behind it (seen live 2026-12-25).
async function readTasks($: any): Promise<{ pages: string[] | null; more: boolean }> {
  const pages: string[] = []
  let cursor: string | undefined
  for (let i = 0; i < MAX_PAGES; i++) {
    const text = await ask($, REMOTE, 'list_triggers', { enabled: true, recurring: false, limit: 100, ...(cursor ? { cursor } : {}) })
    if (text === null) return { pages: null, more: false }
    pages.push(text)
    if (!/"has_more"\s*:\s*true/.test(text)) return { pages, more: false }
    cursor = text.match(/"next_cursor"\s*:\s*"([^"]+)"/)?.[1]
    if (!cursor) return { pages, more: true } // more exists and cannot be reached: unread, never "none"
  }
  return { pages, more: true }
}

async function judge($: any, event: 'advise' | 'stop', e: any): Promise<Verdict | null> {
  const [session, tasks] = await Promise.all([ask($, REMOTE, 'get_session', {}), readTasks($)])
  // Most turn ends stop here: no scheduled task on the server names this session, so there is nothing to judge.
  const id = session?.match(/"ccr"\s*:\s*\{\s*"id"\s*:\s*"(?:session|cse)_(\w+)"/)?.[1]
  if (id && tasks.pages && !tasks.more && !tasks.pages.some(p => p.includes(id))) return null
  const threads = await ask($, 'hearthbot', 'list_threads', { limit: 100 })
  const payload = {
    event, now_ms: await $.clock.now(), session, threads, triggers: tasks.pages, triggers_more: tasks.more,
    seen: await read($, seen), transcript_path: typeof e?.transcript_path === 'string' ? e.transcript_path : null,
  }
  const r = await $.process.run(['python3', '-I', `${$.plugin.root}/hooks/thread-reminder-guard.py`],
    { stdin: JSON.stringify(payload), timeoutMs: 10_000 })
  if (r?.exitCode !== 0) return null
  const v = JSON.parse(String(r.stdout ?? ''))
  return v && typeof v.verdict === 'string' ? v : null
}

// The end-of-turn question, asked at Stop and at the call that ends a silent turn; the text to refuse with, or null.
async function refusal($: any, e: any): Promise<string | null> {
  try {
    const v = await judge($, 'stop', e)
    const key = v?.key
    if (key) await update($, seen, l => [...l, key].slice(-MAX_SEEN))
    try { $.ui.log(`${OWN} ${v ? `${v.verdict}: ${v.reason}` : 'nothing pending'}`, { to: 'debug' }) } catch { /* best effort */ }
    return typeof v?.block === 'string' && v.block !== '' ? v.block : null
  } catch { return null }
}

export const register: Register = on => {
  // Advice at the moment the wake-up is scheduled, in every mode; the call itself is never touched. It is a tool.call
  // hook after next(e): the check reads the server's list, and the new wake-up is on it only once the call has run.
  // (A classic.PostToolUse hook with a `tool` matcher never fired when tried live, 2026-12-25.)
  on('tool.call', { tool: SCHEDULES }, async ($, e, next) => {
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    let advice: string | null = null
    try { advice = (await judge($, 'advise', e))?.advice ?? null } catch { /* fail open */ }
    return advice ? { ...ran, context: [...(ran.context ?? []), advice] } : ran
  }).catch(($, e, next) => next(e))

  // After no_reply_needed the turn is over and a Stop block is ignored (measured live, 2026-12-25), so it is asked here.
  on('tool.call', { tool: SILENT_END }, async ($, e, next) => {
    const deny = await refusal($, e)
    return deny ? { deny } : next(e)
  }).catch(($, e, next) => next(e))

  on('classic.Stop', async ($, e, next) => {
    const block = await refusal($, e)
    return block ? { block } : next(e)
  }).catch(($, e, next) => next(e))
}
