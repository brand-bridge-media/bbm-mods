import type { Register } from 'claude-code'

import { askOut, inShadow, judge, orderKeys, shadowOf, WORK_LISTS_REL } from './logic'
import type { Verdict } from './logic'

// Why (LC-2683): see ./logic.ts. This file finds the clone's work list, routes Supabase SQL and shell rpc calls to
// judge(), and turns the verdict into a deny, an ask, or (in the shadow days) a note the model and the operator see.

function say($: any, text: string): string {
  try { $.ui.toast(text.slice(0, 200)) } catch { /* a toast never changes a verdict */ }
  return text
}

// Where the work list lives: BBM_INFRA_PATH first, then the session root, then a clone beside it (project threads run
// in /home/claude with the clone in /home/claude/bbm-infrastructure). Read fresh on each relevant call: the file is
// the spine's live plan, and a stale copy would guard yesterday's keys.
async function loadOrders($: any): Promise<Set<string> | undefined> {
  const roots: string[] = []
  try { const env = await $.env.get('BBM_INFRA_PATH'); if (env) roots.push(String(env)) } catch { /* unset */ }
  try {
    const root = await $.session.root()
    if (root) roots.push(String(root), `${String(root).replace(/\/$/, '')}/bbm-infrastructure`)
  } catch { /* no root */ }
  roots.push('/home/user/bbm-infrastructure', '/home/claude/bbm-infrastructure')
  for (const r of roots) {
    try {
      const keys = orderKeys(String(await $.fs.read(`${r.replace(/\/$/, '')}/${WORK_LISTS_REL}`)))
      if (keys) return keys
    } catch { /* try the next root */ }
  }
  return undefined
}

// Adds a note the model reads in the tool result (shadow would-deny / would-ask, NOT CHECKED).
function withNote(ran: any, note: string): any {
  return { ...ran, context: [...(ran?.context ?? []), note] }
}

async function nowMs($: any): Promise<number> {
  try { const v = await $.clock.now(); if (typeof v === 'number' && v > 0) return v } catch { /* no clock */ }
  return Date.now()
}

// Cheap prefilter: only calls that name one of the six functions load the work list.
const MAYBE = /record_refresh_step|set_refresh_run_job|mark_hand_work|ask_track|respond|follow_up/i

async function verdictFor($: any, e: any): Promise<Verdict> {
  const tool = String(e.tool ?? '')
  const shell = tool === 'Bash'
  const text = String(shell ? e.command ?? '' : e.query ?? '')
  if (!MAYBE.test(text)) return { kind: 'allow' }
  if (shell && !/\/rpc\/|\.rpc\(/i.test(text)) return { kind: 'allow' }
  return judge(text, shell, await loadOrders($))
}

export const register: Register = on => {
  // Deny (or, while in shadow, a would-deny note) and NOT CHECKED notes.
  on('tool.call', { tool: /^(mcp__Supabase\w*__execute_sql|Bash)$/ }, async ($, e, next) => {
    const v = await verdictFor($, e)
    if (v.kind === 'deny') {
      if (!inShadow(await nowMs($))) return { deny: say($, v.text) }
      const note = say($, shadowOf(v))
      const ran = await next(e)
      return withNote(ran, note)
    }
    if (v.kind === 'note' || (v.kind === 'ask' && inShadow(await nowMs($)))) {
      const note = say($, v.kind === 'ask' ? shadowOf(v) : v.text)
      const ran = await next(e)
      return withNote(ran, note)
    }
    return next(e)
  // Fail open: a bug here must never stop a tool call (the spine refuses a hand-written answer anyway).
  }).catch(($, e, next) => next(e))

  // Ask: the engine's own permission prompt carries it (an unanswered ask refuses), as in child-model-guard.
  on('classic.PreToolUse', { tool: /^(mcp__Supabase\w*__execute_sql|Bash)$/ }, async ($, e, next) => {
    const out = askOut(await verdictFor($, e), inShadow(await nowMs($)))
    if (!out) return next(e)
    say($, out.ask)
    return out
  }).catch(($, e, next) => next(e))
}
