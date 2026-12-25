import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Ledger } from '../types'
import { fromConnector, fromShell, keyIn } from './issues'
import { MOD_TOOLS, OWN_MOD, modActionsIn, withModActions } from './modlog'

// Session close-out: the daily ritual that used to drive the end-of-session
// INGEST was retired 2026-10-06 (knowledge-system SKILL.md:43), so nothing
// asks a session "did you finish properly?" any more. This mod learns what the
// session touched from tool calls it actually observed, and on /close-out (or a
// turn that sounds like wrapping up) lists the obligations still unmet.
// It is a nudge: it never denies a call, never calls a model ($0), and never
// touches the operator's two gates (live-site publish, irreversible money/data).
// bbm-work #3052 (2026-12-25): tickets are GitHub issues, read from the connector and from `gh api`.
// The refresh steps left this list: every live run is a spine run (pipeline 3), whose own jobs run the
// check after publish and close the run, and Analytics tracks the page after that (docs/refresh-spine-v2.md).
// Open child sessions left with fleet-tracker (bbm-work #3159).

const KEY = 'session-close:ledger'
// A quiet stretch of turns after which an unmet obligation is worth repeating.
const NUDGE_EVERY_TURNS = 6
// "Non-trivial work" for the INGEST obligation: this many work signals.
const NONTRIVIAL = 2

const blank = (): Ledger => ({
  turns: 0, lastNudgeTurn: 0, served: [], commented: [], webflowWrites: 0, prsMerged: 0,
  commits: 0, prsOpened: 0, ingests: 0, modActions: [], lastModListTurn: 0,
})

const ledger = atom({ plugin: 'session-close', key: 'ledger' } as const, blank())

type Unmet = { id: string; text: string; rule: string }

// ---------------------------------------------------------------------------
// Mod actions (LC-1711). Every bbm mod that denies, asks, blocks or changes something starts its
// message with `[mod:<name>]` and fires a toast with the same text. `$.store` is private to one
// plugin, so no shared log is possible; instead this mod reads the prefix off what it can SEE:
// the result or deny text of every tool call that reaches its hook, and every toast any plugin
// fires. Business analogy: not a shared logbook, a clerk who notes every stamped form that crosses
// the desk. A mod action it never sees (a hook order that denies beneath it, a toast-less path) is
// not listed; the list is a floor, not a census.
// ---------------------------------------------------------------------------

const modActionsLine = (l: Ledger): string =>
  (l.modActions ?? []).length === 0
    ? 'Mod actions this session: none seen'
    : `Mod actions this session: ${(l.modActions ?? []).map(a => `[${a}]`).join(' ')}`

// ---------------------------------------------------------------------------
// Detection. Everything below is a pure function of (tool name, input, result
// text) so the same logic is easy to reason about; the hooks only call it.
// ---------------------------------------------------------------------------

// MCP tools are `mcp__<server>__<tool>` and the server is an opaque id here,
// so match on the tool name alone.
const shortName = (tool: string): string => tool.split('__').pop() ?? tool
const blobOf = (v: unknown): string => {
  try { return JSON.stringify(v ?? '') } catch { return '' }
}
const add = (list: string[], keys: string[]): string[] => [...list, ...keys.filter(k => !list.includes(k))]

const WEBFLOW_TOOL = /^(data_[a-z_]+_tool|asset_tool|designer_tool)$/
// `publish(?!ed)`: a read like list_published_items is not a write or a publish.
const WEBFLOW_WRITE = /create|update|delete|publish(?!ed)|set_|bulk|add_/i
// SQL with comments and string literals blanked (single-quoted, with '' escapes,
// and $tag$...$tag$), so text inside them can never pass for a statement target.
// An unterminated literal runs to the end: unscannable text earns no credit.
function codeOf(q: string): string {
  let out = ''
  let i = 0
  while (i < q.length) {
    const c = q[i]
    if (c === '-' && q[i + 1] === '-') {
      const nl = q.indexOf('\n', i)
      i = nl < 0 ? q.length : nl
    } else if (c === '/' && q[i + 1] === '*') {
      const end = q.indexOf('*/', i + 2)
      i = end < 0 ? q.length : end + 2
      out += ' '
    } else if (c === "'") {
      let j = i + 1
      for (; j < q.length; j++) {
        if (q[j] === "'" && q[j + 1] === "'") j++
        else if (q[j] === "'") break
      }
      out += "''"
      i = j + 1
    } else if (c === '$') {
      const m = /^\$[A-Za-z_]*\$/.exec(q.slice(i))
      if (m) {
        const end = q.indexOf(m[0], i + m[0].length)
        out += "''"
        i = end < 0 ? q.length : end + m[0].length
      } else {
        out += c
        i++
      }
    } else {
      out += c
      i++
    }
  }
  return out
}

const actionNames = (i: any): string[] => {
  const list = Array.isArray(i?.actions) ? i.actions : i?.actions ? [i.actions] : []
  const names: string[] = []
  for (const a of list) {
    if (typeof a === 'string') names.push(a)
    else if (a && typeof a === 'object') names.push(...Object.keys(a))
  }
  if (typeof i?.action === 'string') names.push(i.action)
  return names
}

function observe(l: Ledger, tool: string, input: any, resultText: string): Ledger {
  const name = shortName(tool)
  const next: Ledger = { ...l }

  // knowledge-system SKILL.md:154 -- INGEST is an INSERT INTO
  // public.knowledge_memories; session-handoff SKILL.md:281 "Run the inserts directly."
  if (name === 'execute_sql') {
    const q = String(input?.query ?? '')
    if (/\binsert\s+into\s+(?:public\.)?knowledge_memories\b/i.test(codeOf(q))) next.ingests += 1
  }

  // Webflow writes: one of the signals that the session did real work.
  if (WEBFLOW_TOOL.test(name)) {
    // Match action NAMES (the keys of each `actions` entry, or an `action`
    // string), never the serialized payload: an id like "my_publish_test"
    // must not read as a write.
    if (WEBFLOW_WRITE.test(actionNames(input).join(' '))) next.webflowWrites += 1
  }

  if (name === 'merge_pull_request') next.prsMerged += 1
  // Branches, commits, pull requests and issue comments, through the connector or `gh api` (./issues.ts).
  const seen = tool === 'Bash' ? fromShell(String(input?.command ?? ''), resultText) : fromConnector(name, input)
  next.served = add(next.served, seen.served)
  next.commented = add(next.commented, seen.commented)
  next.prsOpened += seen.prs
  next.commits += seen.commits
  return next
}

// ---------------------------------------------------------------------------
// Obligations. Each carries the skill line it comes from so the checklist
// answers "says who?" without opening a skill.
// ---------------------------------------------------------------------------

function unmet(l: Ledger): Unmet[] {
  const out: Unmet[] = []
  const work = l.webflowWrites + l.prsMerged + l.commits + l.prsOpened

  if (work >= NONTRIVIAL && l.ingests === 0) {
    out.push({
      id: 'ingest',
      text: `Knowledge INGEST: ${work} work signals this session, no INSERT into knowledge_memories`,
      rule: 'knowledge-system SKILL.md:52 (after non-trivial work) + :154',
    })
  }
  for (const k of l.served) {
    if (!l.commented.includes(k)) {
      out.push({
        id: `issue:${k}`,
        text: `Issue: no comment on ${k}, which this session worked on`,
        rule: "the operator's standing rule: do, verify, update the ticket (an issue's newest comment is its state, CLAUDE.md section 1)",
      })
    }
  }
  return out
}

function checklist(l: Ledger): string {
  const list = unmet(l)
  const seen =
    `Seen: ${l.served.length} issue(s), ${l.commented.length} commented, ${l.webflowWrites} Webflow write(s), ` +
    `${l.commits} commit(s), ${l.prsOpened} PR(s) opened, ${l.ingests} ingest(s)`
  if (list.length === 0) return `Close-out: nothing unmet. ${seen}\n${modActionsLine(l)}`
  return [
    `Close-out: ${list.length} unmet`,
    ...list.map(u => `  [ ] ${u.text}\n      rule: ${u.rule}`),
    seen,
    modActionsLine(l),
    'Nudge only: nothing is blocked. Reads never count as meeting an obligation, only the writes above do.',
  ].join('\n')
}

// ---------------------------------------------------------------------------

// Take a saved ledger field by field, keeping only values of the right type, so
// a partial or foreign object cannot suppress an obligation.
function rehydrate(saved: any): Ledger {
  const out: any = blank()
  if (!saved || typeof saved !== 'object') return out
  for (const k of Object.keys(out)) {
    const v = saved[k]
    if (Array.isArray(out[k])) out[k] = Array.isArray(v) ? v.filter((x: unknown) => typeof x === 'string') : out[k]
    else if (typeof v === typeof out[k]) out[k] = v
  }
  // A ledger saved before bbm-work #3052 can hold Jira keys, which nobody can comment on any more.
  out.served = out.served.filter((k: string) => keyIn(k) === k)
  return out
}

// Top-level so the engine can follow `$` into it.
// The ledger is saved WITH the id of the session it belongs to, so a fresh
// session (new id, e.g. after /clear) never inherits another session's unmet
// obligations; a restart or hot reload of the same session keeps its own.
async function mutate($: any, fn: (l: Ledger) => Ledger) {
  await update($, ledger, fn)
  await $.store.set(KEY, { ...(await read($, ledger)), sessionId: await sessionIdOf($) })
}

// '' when the id cannot be read; an empty id never matches on restore.
async function sessionIdOf($: any): Promise<string> {
  try {
    return String((await $.session.id()) ?? '')
  } catch {
    return ''
  }
}

// A nudge mod must never be the reason a tool call, a turn or a redraw fails:
// every hook body runs its own work inside this and then reaches next(e).
function logFailure($: any, where: string, err: unknown): void {
  try {
    $.ui.log(`session-close: ${where} failed (ignored): ${String(err).slice(0, 200)}`, { to: 'debug' })
  } catch {
    // Logging is best effort too.
  }
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    try {
      // $.state is the session's, $.store outlives it. Restore only a ledger
      // saved by THIS session (same id); anything else is another session's.
      const saved = (await $.store.get(KEY)) as (Ledger & { sessionId?: string }) | undefined
      const sid = await sessionIdOf($)
      if (saved && sid !== '' && saved.sessionId === sid && (await read($, ledger)).turns === 0) {
        await update($, ledger, () => rehydrate(saved))
      }
      await $.command.register({ name: 'close-out', description: 'List the close-out obligations still unmet' })
    } catch (err) {
      logFailure($, 'session.start', err)
    }
    return next(e)
  })

  // Observer only: runs the call, then learns from it. A failed call proves
  // nothing was written, so it is not counted. Whatever observing does, the
  // tool's own result goes back untouched.
  on('tool.call', async ($, e: any, next) => {
    const out: any = await next(e)
    // A mod's deny / block / result text carries `[mod:<name>]`: note it even when the call was refused,
    // because a refusal is exactly the action worth listing.
    try {
      const speaks = MOD_TOOLS.test(String(e.tool))
      const found = modActionsIn([
        out?.deny,
        ...(speaks ? [out?.text, out?.result] : []),
        ...(Array.isArray(out?.context) ? out.context : [out?.context]),
      ])
      if (found.length) await mutate($, l => withModActions(l, found))
    } catch (err) {
      logFailure($, 'tool.call mod actions', err)
    }
    if (out?.deny || out?.isError) return out
    try {
      const text = typeof out?.text === 'string' ? out.text : blobOf(out?.result)
      // The engine spreads a tool's arguments beside `tool`; also accept a nested
      // `input` object so a differently-shaped event under-reports nothing.
      const args = e.input && typeof e.input === 'object' ? { ...e, ...e.input } : e
      // A result whose FIRST line reads as an error is not a confirmed write
      // (a later line that merely starts with "error" is ordinary output).
      if (/^\s*(?:error|failed|permission denied)\b/i.test(text)) return out
      await mutate($, l => observe(l, e.tool, args, text))
    } catch (err) {
      logFailure($, 'tool.call', err)
    }
    return out
  })

  // Every mod action fires a toast carrying the same `[mod:<name>]` text, including the ones that
  // never travel in a tool result (a pin, a /draft-done verdict). Observer only: the toast goes on.
  on('ui.toast', async ($, e: any, next) => {
    try {
      const found = modActionsIn([e.text])
      if (found.length) await mutate($, l => withModActions(l, found))
    } catch (err) {
      logFailure($, 'ui.toast', err)
    }
    return next(e)
  })

  on('command.run', { command: 'close-out' }, async $ => {
    try {
      return { text: checklist(await read($, ledger)) }
    } catch (err) {
      logFailure($, 'command.run', err)
      return { text: `Close-out: could not read the ledger (${String(err).slice(0, 120)}).` }
    }
  })

  // One-line nudge, only when something is unmet, only after the session
  // touched something, and only on a wrap-up-sounding answer or after a long
  // stretch of quiet turns. Never a block.
  on('turn.complete', async ($, e: any, next) => {
    if (e.agentId) return next(e)
    try {
      await mutate($, l => ({ ...l, turns: l.turns + 1 }))
      const l = await read($, ledger)
      const list = unmet(l)
      const wrap = /\b(done|merged|shipped|wrapp?(?:ing|ed)(?: it)? up|all set|closing|handoff|READY:|NEEDS YOU:|NEEDS STAN:)/i.test(String(e.answer ?? ''))
      if (list.length === 0) {
        $.ui.status(undefined)
        // Nothing unmet, but a wrap-up turn still lists what the mods did this session.
        if (wrap && (l.modActions ?? []).length > 0 && (l.lastModListTurn ?? 0) !== l.turns) {
          $.ui.toast(`[mod:${OWN_MOD}] ${modActionsLine(l)}`)
          await mutate($, x => ({ ...x, lastModListTurn: x.turns }))
        }
      } else if (wrap || l.turns - l.lastNudgeTurn >= NUDGE_EVERY_TURNS) {
        $.ui.status(`close-out: ${list.length} unmet (${list.map(u => u.id.split(':')[0]).join(', ')}) /close-out`)
        if (wrap) $.ui.toast(`[mod:${OWN_MOD}] ${list.length} close-out item(s) unmet: /close-out. ${modActionsLine(l)}`)
        await mutate($, x => ({ ...x, lastNudgeTurn: x.turns }))
      }
    } catch (err) {
      logFailure($, 'turn.complete', err)
    }
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    try {
      const l = await read($, ledger)
      const list = unmet(l)
      if (e.props.hasSurvey || list.length === 0 || l.lastNudgeTurn === 0) return next(e)
      const { Box, Text } = $.ui.resolve(e)
      return (
        <Box>
          <Text color="warning" wrap="truncate-end">
            Close-out: {list.length} unmet, /close-out to see them
          </Text>
        </Box>
      )
    } catch (err) {
      logFailure($, 'ui.render', err)
      return next(e)
    }
  })
}
