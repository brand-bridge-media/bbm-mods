import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { Clock } from '../types'
import {
  CAUSE_TICKETS, GH, LOG, OWN, POLL_MS, STAGES, causeTicketFor, clockKey, decide, freshlyOpened, issueRef, issueStateFrom,
  issueUrl, normalisePr, occurrenceBody, operatorAsk, parseCheckRuns, parsePr, prNumberFrom, readReport, routeOccurrence,
  timing,
} from './logic'
import type { Observation, Report } from './logic'

// Why (LCH-600): see ./logic.ts. This file starts clocks on PRs, polls them, wakes the session, and writes the
// occurrence as a GitHub issue comment (LC-2141: Jira is read-only since 2026-12-13).

const clocks = atom({ plugin: 'slowness-report', key: 'clocks' } as const, [] as Clock[])
// Set by /slow; the next report is recorded as the operator's.
const operatorAsked = atom({ plugin: 'slowness-report', key: 'operatorAsked' } as const, false)

// The GitHub connector is named differently across sessions (same list as ci-preflight); try each in order. GH is the
// `gh` command, last: project threads have no connector (bbm-work#3159).
const GITHUB_SERVERS = ['github', 'GitHub_Custom', GH]
const pendingWakes: string[] = []
let ticking = false
let busy = false

function textOf(r: { content?: readonly unknown[] }): string {
  return (r.content ?? []).map(c => String((c as { text?: unknown }).text ?? '')).join('')
}

async function mcp($: any, server: string, tool: string, args: Record<string, unknown>): Promise<string | undefined> {
  return (await mcpCall($, server, tool, args)).text
}

// The four GitHub calls this mod makes, as `gh api` argument lists (bbm-work#3159). The body travels as one argument,
// never through a shell, so nothing in it can run.
function ghArgs(tool: string, a: Record<string, any>): string[] | undefined {
  const repo = `repos/${a.owner}/${a.repo}`
  if (tool === 'pull_request_read' && a.method === 'get') return [`${repo}/pulls/${a.pullNumber}`]
  if (tool === 'pull_request_read' && a.method === 'get_check_runs') return [`${repo}/commits/refs%2Fpull%2F${a.pullNumber}%2Fhead/check-runs?per_page=100`]
  if (tool === 'issue_read') return [`${repo}/issues/${a.issue_number}`]
  if (tool === 'add_issue_comment') return ['-X', 'POST', `${repo}/issues/${a.issue_number}/comments`, '-f', `body=${a.body}`]
  return undefined
}

async function ghCall($: any, tool: string, args: Record<string, unknown>): Promise<{ text?: string, error?: string }> {
  const argv = ghArgs(tool, args)
  if (!argv) return { error: `no gh form of ${tool}` }
  const r = await $.process.run(['gh', 'api', ...argv], { timeoutMs: 20_000 })
  return r?.exitCode === 0 ? { text: String(r.stdout ?? '') }
    : { error: String(r?.stderr || r?.stdout || 'gh failed').slice(0, 300) }
}

// Why (LCH-600): the first live wake (#2897, 2026-11-05) got "did not take the occurrence" with no reason,
// so nobody could tell a guard denial from a wrong server name. The error text now travels with the fallback.
async function mcpCall($: any, server: string, tool: string, args: Record<string, unknown>): Promise<{ text?: string, error?: string }> {
  try {
    if (server === GH) return await ghCall($, tool, args)
    const r = await $.mcp.call(server, tool, args)
    return r.isError ? { error: textOf(r).slice(0, 300) || 'isError with no text' } : { text: textOf(r) }
  } catch (err) { return { error: String((err as Error)?.message ?? err).slice(0, 300) } }
}

function flush($: any) {
  if (pendingWakes.length === 0) return
  const wakes = pendingWakes.splice(0)
  Promise.resolve()
    .then(async () => {
      try { $.ui.toast(wakes[0]!.slice(0, 200)) } catch { /* a toast never changes a wake */ }
      await $.prompt.submit({ text: wakes.join('\n\n') })
    })
    .catch(() => { pendingWakes.unshift(...wakes) })
}

async function observe($: any, c: Clock): Promise<Observation> {
  const pr = parsePr((await mcp($, c.server, 'pull_request_read', { method: 'get', owner: c.owner, repo: c.repo, pullNumber: c.number })) ?? '')
  if (!pr) return { kind: 'error' }
  if (pr.merged || pr.state === 'closed') return { kind: 'pr', pr }
  const runs = parseCheckRuns((await mcp($, c.server, 'pull_request_read',
    { method: 'get_check_runs', owner: c.owner, repo: c.repo, pullNumber: c.number, perPage: 100 })) ?? '')
  return { kind: 'pr', pr, runs }
}

async function tick($: any) {
  if (busy) return
  busy = true
  try {
    const now = await $.clock.now()
    for (const c of await read($, clocks)) {
      const d = decide(c, await observe($, c), now)
      if (d.wake) { pendingWakes.push(d.wake); flush($) }
      const same = (x: Clock) => clockKey(x) === clockKey(c)
      await update($, clocks, l => (d.done ? l.filter(x => !same(x)) : l.map(x => (same(x) ? { ...x, ...d.patch } : x))))
    }
  } catch { /* a failed tick is retried by the next one */ } finally {
    busy = false
  }
}

async function start($: any, c: Omit<Clock, 'startedAt' | 'nextWake'>, startedAt?: number) {
  const now = await $.clock.now()
  const exists = (await read($, clocks)).some(x => clockKey(x) === clockKey(c))
  // Arming auto-merge on a PR this session already timed keeps the original start: the clock measures change-to-live.
  if (!exists) await update($, clocks, l => [...l, { ...c, startedAt: startedAt ?? now, nextWake: 0 }].slice(-20))
  if (!ticking) {
    ticking = true
    $.clock.every(POLL_MS, () => { void tick($) })
  }
}

async function file($: any, r: Report): Promise<string> {
  const now = await $.clock.now()
  const all = await read($, clocks)
  const first = all[0]
  const key = normalisePr(r.pr, first ? { owner: first.owner, repo: first.repo } : undefined)
  const clock = key ? all.find(c => clockKey(c) === key) : undefined
  const report: Report = { ...r, ...(key ? { pr: key } : {}) }
  const t = timing(report, clock, now)

  if (clock?.reportedTo) {
    return `${OWN} ${key} is already recorded as one occurrence on ${clock.reportedTo}; one PR is one occurrence, so nothing was added.`
  }
  // LCH-720: read the owner's state first; a closed owner sends the occurrence to the log, with a note.
  // The write tries the server that answered the read first, then the others: a server that errored did not post,
  // so falling through cannot double a comment, and one flaky connector cannot lose the occurrence.
  const owner = causeTicketFor(report)
  const servers = clock?.server ? [clock.server, ...GITHUB_SERVERS.filter(s => s !== clock.server)] : GITHUB_SERVERS
  let state: string | undefined
  let via: string | undefined
  if (owner !== LOG) {
    const o = issueRef(owner)
    for (const server of o ? servers : []) {
      const r = await mcpCall($, server, 'issue_read', { method: 'get', owner: o!.owner, repo: o!.repo, issue_number: o!.number })
      if (r.text === undefined) continue
      state = issueStateFrom(r.text)
      via = server
      break
    }
  }
  const route = routeOccurrence(owner, state)
  const ticket = route.ticket
  const target = issueRef(ticket)!
  const body = occurrenceBody(report, t, now, route.note)
  let sent: { text?: string, error?: string } = { error: 'no GitHub connector answered' }
  for (const server of via ? [via, ...servers.filter(s => s !== via)] : servers) {
    sent = await mcpCall($, server, 'add_issue_comment', { owner: target.owner, repo: target.repo, issue_number: target.number, body })
    if (sent.text !== undefined) break
  }
  if (sent.text === undefined) {
    return `${OWN} GitHub did not take the occurrence (add_issue_comment said: ${sent.error ?? 'nothing'}). ` +
      `Add this as ONE comment on ${issueUrl(target)} yourself (add_issue_comment, or gh api -X POST ` +
      `repos/${target.owner}/${target.repo}/issues/${target.number}/comments; never open an issue for it):\n${body}`
  }
  if (clock) await update($, clocks, l => l.map(c => (clockKey(c) === clockKey(clock) ? { ...c, reportedTo: ticket } : c)))
  return `${OWN} recorded one occurrence on ${ticket} (${issueUrl(target)}), the issue that owns "${report.stage}". ` +
    'Tell the operator in one plain sentence what is stuck, why, and that it was recorded there.'
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await $.tool.register({
      name: 'report',
      description:
        `Record ONE slowness occurrence as a comment on the GitHub issue that owns its cause (${[...new Set(Object.values(CAUSE_TICKETS))].join(', ')} unless cause_ticket names another); never creates an issue. ` +
        'Call it when this mod wakes you, when the operator runs /slow, or whenever a change of yours is taking far longer than it should. ' +
        'Measure first: stage and evidence come from check runs, merge-train status and workflow runs, not from memory.',
      inputSchema: {
        type: 'object',
        properties: {
          subject: { type: 'string', description: 'What was being changed, in plain words (e.g. "record 7 product picks for the family-sofa article").' },
          stage: { type: 'string', enum: [...STAGES], description: 'Where most of the time went.' },
          cause: { type: 'string', description: 'Why, in one or two sentences.' },
          evidence: { type: 'string', description: 'Run ids, check names, queued/started times, minutes per stage.' },
          fix: { type: 'string', description: 'What would stop it recurring (and any ticket that already owns that fix).' },
          cause_ticket: { type: 'string', description: 'Optional: an existing GitHub issue that owns this cause better than the default, as owner/repo#N or WORK-n (e.g. brand-bridge-media/bbm-work#418).' },
          pr: { type: 'string', description: 'owner/repo#N (or a PR URL) if a PR is involved; links the report to the mod\'s measured clock.' },
          started_at: { type: 'string', description: 'ISO time the change started, when no PR clock ran.' },
          waited_minutes: { type: 'number' },
          still_waiting: { type: 'boolean' },
        },
        required: ['subject', 'stage', 'cause', 'evidence', 'fix'],
      },
    })
    await $.command.register({ name: 'slow', description: `Something is taking too long: diagnose it and record the cause on ${LOG}`, argumentHint: '[what is stuck]' })
    return started
  }).catch(($, e, next) => next(e))

  // e carries the tool's arguments flat (same as pr-ci-watch's watch_pr handler reads e.owner / e.pullNumber).
  on('tool.call', { tool: 'mcp__slowness-report__report' }, async ($, e: any) => {
    const fromOperator = await read($, operatorAsked)
    const r = readReport(e as Record<string, unknown>, fromOperator ? 'operator' : 'session')
    if (typeof r === 'string') return { result: r }
    const all = await read($, clocks)
    const woke = all.some(c => c.nextWake > 0 && r.pr && normalisePr(r.pr, { owner: c.owner, repo: c.repo }) === clockKey(c))
    const out = await file($, woke && !fromOperator ? { ...r, source: 'auto' } : r)
    if (fromOperator) await update($, operatorAsked, () => false)
    return { result: out }
  }).catch(() => ({ result: `${OWN} could not record the occurrence; add it yourself as one comment on ${LOG} (never a new issue).` }))

  on('command.run', { command: 'slow' }, async ($, e) => {
    await update($, operatorAsked, () => true)
    const ask = operatorAsk(e.args)
    pendingWakes.push(ask)
    flush($)
    return { text: `${OWN} diagnosing what is slow; the cause will be recorded on ${LOG} or the issue that owns it.` }
  })

  // Clocks start where a change enters the pipeline: a new PR, or auto-merge armed on one.
  on('tool.call', { tool: /^mcp__.*__create_pull_request$/ }, async ($, e, next) => {
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    const a = e as any
    const number = prNumberFrom(String((ran as any).text ?? JSON.stringify((ran as any).result ?? '')))
    if (!a.owner || !a.repo || number === undefined) return ran
    await start($, { owner: String(a.owner), repo: String(a.repo), number, server: String(a.tool).split('__')[1] ?? 'github' })
    return ran
  // Fail open: a bug here must never change the tool call's outcome.
  }).catch(($, e, next) => next(e))

  // The same clock for a PR opened with `gh api`: the session subscribes to it right after (bbm-work#3159).
  on('tool.call', { tool: /^mcp__.*__subscribe_pr_activity$/ }, async ($, e, next) => {
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    try {
      const a = e as any
      const pr = { owner: String(a.owner ?? ''), repo: String(a.repo ?? ''), number: Number(a.pullNumber) }
      if (!pr.owner || !pr.repo || !Number.isInteger(pr.number)) return ran
      const text = await mcp($, GH, 'pull_request_read', { method: 'get', owner: pr.owner, repo: pr.repo, pullNumber: pr.number })
      const openedAt = freshlyOpened(text ?? '', await $.clock.now())
      if (openedAt !== undefined) await start($, { ...pr, server: GH }, openedAt)
    } catch { /* a clock that does not start never changes the subscription */ }
    return ran
  }).catch(($, e, next) => next(e))

  on('tool.call', { tool: /^mcp__.*__enable_pr_auto_merge$/ }, async ($, e, next) => {
    const ran = await next(e)
    if (ran.deny !== undefined || ran.isError) return ran
    const a = e as any
    const number = Number(a.pullNumber)
    if (!a.owner || !a.repo || !Number.isInteger(number)) return ran
    const server = String(a.tool).split('__')[1] ?? 'github'
    // A PR opened elsewhere: its real start is its created_at, read once.
    let createdAt: number | undefined
    try {
      const v = JSON.parse((await mcp($, server, 'pull_request_read', { method: 'get', owner: a.owner, repo: a.repo, pullNumber: number })) ?? '')
      const t = Date.parse(v?.created_at)
      if (Number.isFinite(t)) createdAt = t
    } catch { /* unknown: start now */ }
    await start($, { owner: String(a.owner), repo: String(a.repo), number, server }, createdAt)
    return ran
  }).catch(($, e, next) => next(e))

  on('turn.complete', async ($, e, next) => {
    const res = await next(e)
    flush($)
    return res
  })
}
