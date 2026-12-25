import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Receipt } from '../types'

// Why (LC-2167): see ./idle-backstop-guard.py, which holds every decision and its tests. This file hands it the turn's
// transcript, reads what it asks for, and acts on the answer.
//
// Fail open everywhere: an unreadable source or a crash allows the turn to end with a NOT CHECKED
// toast. Only a clear BLOCK from the check ever stops a turn.
const OWN = '[mod:idle-backstop-guard]'
const SERVER = 'claude-code-remote'
// PRs whose live state is read before a refusal; the rest stay unread, and an unread PR is never refused.
const MAX_READS = 10

const blocks = atom({ plugin: 'idle-backstop-guard', key: 'blocks' } as const, 0)
const receipt = atom({ plugin: 'idle-backstop-guard', key: 'receipt' } as const, null as Receipt | null)

type Verdict = Pick<Receipt, 'verdict' | 'reason'> & { block: string | null; needs?: string[]; shadow?: string; released?: boolean }

// --- $ helpers: they live here because the plugin validator follows $ only into functions
// declared in the hook's own file.
function toast($: any, text: string): void {
  try { $.ui.toast(text.split('\n')[0]!.slice(0, 200)) } catch { /* a toast never changes a verdict */ }
}

async function readSession($: any): Promise<string | null> {
  try {
    const out: any = await $.mcp.call(SERVER, 'get_session', {})
    if (!out || out.isError) return null
    const c = out.result?.content ?? out.content ?? out.result
    return typeof c === 'string' ? c : Array.isArray(c) ? c.map((b: any) => String(b?.text ?? '')).join('') : null
  } catch { return null }
}

// `pr:owner/repo#n` -> what GitHub says now. A transcript can miss a merge (no event arrived, or the PR was closed by
// someone else), and refusing a turn over a PR that is already merged is the one wrong block this guard could make.
async function readState($: any, key: string): Promise<string | null> {
  const m = key.match(/^pr:([\w.-]+\/[\w.-]+)#(\d+)$/)
  if (!m) return null
  try {
    const r = await $.process.run(['gh', 'api', `repos/${m[1]}/pulls/${m[2]}`, '--jq', '.state'], { timeoutMs: 10_000 })
    const state = String(r?.stdout ?? '').trim()
    return r?.exitCode === 0 && (state === 'open' || state === 'closed') ? state : null
  } catch { return null }
}

async function ask($: any, payload: unknown): Promise<Verdict | null> {
  try {
    const r = await $.process.run(['python3', '-I', `${$.plugin.root}/hooks/idle-backstop-guard.py`],
      { stdin: JSON.stringify(payload), timeoutMs: 10_000 })
    if (r?.exitCode !== 0) return null
    const v = JSON.parse(String(r.stdout ?? ''))
    // Only the known verdicts count, and a BLOCK must carry its text: anything else is "did not answer" (NOT CHECKED),
    // so a malformed answer can neither count as a refusal nor pass silently.
    const ok = v && ['PASS', 'BLOCK', 'NOT CHECKED', 'OFF'].includes(v.verdict) && typeof v.reason === 'string'
    return ok && (v.verdict !== 'BLOCK' || (typeof v.block === 'string' && v.block !== '')) ? v : null
  } catch { return null }
}

async function judgeTurnEnd($: any, e: any): Promise<Verdict> {
  const payload = {
    transcript_path: typeof e?.transcript_path === 'string' && e.transcript_path !== '' ? e.transcript_path : null,
    blocks: await read($, blocks),
  }
  const silent: Verdict = { verdict: 'NOT CHECKED', reason: 'the check did not answer; not blocking', block: null }
  const first = await ask($, payload)
  // Only a turn end that would be refused costs the GitHub reads and the session read.
  if (!Array.isArray(first?.needs)) return first ?? silent
  const keys = first.needs.slice(0, MAX_READS)
  const [session, ...states] = await Promise.all([readSession($), ...keys.map(k => readState($, k))])
  return (await ask($, { ...payload, session, pr_states: Object.fromEntries(keys.map((k, i) => [k, states[i]])) })) ?? silent
}

async function settle($: any, v: Verdict): Promise<void> {
  const now = await $.clock.now()
  await update($, receipt, () => ({ at: now, verdict: v.verdict, reason: v.reason }))
  try { $.ui.log(`${OWN} receipt: ${v.verdict}: ${v.reason}`, { to: 'debug' }) } catch { /* best effort */ }
  if (v.verdict === 'BLOCK') await update($, blocks, n => n + 1)
  // PASS, or a release after MAX_BLOCKS refusals: re-arm, so the next turn end is judged afresh (CI review, LC-2043).
  else if (v.verdict === 'PASS' || v.released === true) await update($, blocks, () => 0)
  if (v.verdict === 'BLOCK') toast($, v.block ?? `${OWN} ${v.reason}`)
  // Shadow mode (principle 15 step 4): say what the rule WOULD have blocked, so a person can read it; never block.
  else if (v.verdict === 'NOT CHECKED') toast($, v.shadow || `${OWN} NOT CHECKED: ${v.reason}`)
}

export const register: Register = on => {
  on('classic.Stop', async ($, e, next) => {
    let v: Verdict
    try { v = await judgeTurnEnd($, e) } catch { v = { verdict: 'NOT CHECKED', reason: 'the guard crashed; not blocking', block: null } }
    try { await settle($, v) } catch { /* a receipt failure never changes the verdict */ }
    return v.verdict === 'BLOCK' && v.block ? { block: v.block } : next(e)
  // Fail open: a bug here must never trap a session.
  }).catch(($, e, next) => next(e))
}
