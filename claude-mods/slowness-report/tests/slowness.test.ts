import { test, expect, mock } from 'claude-code/testing'

import {
  BUDGET_MS, CAUSE_TICKETS, LOG, OWN, STAGES, WAKE_AT_MS, causeTicketFor, decide, freshlyOpened, issueRef, issueStateFrom, issueUrl,
  normalisePr, occurrenceBody, operatorAsk, parseCheckRuns, parsePr, prNumberFrom, readReport, routeOccurrence,
  summariseRuns, timing,
} from '../hooks/logic'

const MIN = 60_000
// The real incident that started LCH-600: PR #2866 opened 15:19:18Z, still unmerged at 16:35Z.
const T0 = Date.parse('2026-11-05T15:19:18Z')
const C = { owner: 'brand-bridge-media', repo: 'bbm-infrastructure', number: 2866, server: 'github', startedAt: T0, nextWake: 0 }
const open = (extra: Record<string, unknown> = {}) => ({ kind: 'pr' as const, pr: { state: 'open', merged: false, autoMerge: true, ...extra }, runs: [
  { name: 'independent-review', status: 'queued', conclusion: null },
  { name: 'quick-checks', status: 'in_progress', conclusion: null },
  { name: 'lint', status: 'completed', conclusion: 'success' },
] })

test('under budget: no wake; over budget: one wake naming the facts and the report tool', () => {
  expect(decide(C, open(), T0 + 29 * MIN)).toEqual({ done: false, patch: { errors: 0 } })
  const d = decide(C, open(), T0 + BUDGET_MS + MIN)
  expect(d.patch!.nextWake).toBe(1)
  expect(d.wake!.startsWith(`${OWN} brand-bridge-media/bbm-infrastructure#2866 is over its time budget`)).toBe(true)
  expect(d.wake).toContain('31 min ago (budget 30 min)')
  expect(d.wake).toContain('1 queued (independent-review)')
  expect(d.wake).toContain('mcp__slowness-report__report')
  // The same threshold does not wake twice.
  expect(decide({ ...C, nextWake: 1 }, open(), T0 + 40 * MIN).wake).toBeUndefined()
})

test('one wake per PR: one PR is one occurrence', () => {
  expect(WAKE_AT_MS.length).toBe(1)
  expect(decide({ ...C, nextWake: 1 }, open(), T0 + 500 * MIN).wake).toBeUndefined()
  const d = decide(C, open(), T0 + BUDGET_MS + MIN)
  expect(d.wake).toContain('ONE occurrence comment on the ticket that owns that cause')
  expect(d.wake).toContain('never a new ticket')
})

test('merged or closed ends the clock quietly; read errors give up after five', () => {
  expect(decide(C, { kind: 'pr', pr: { state: 'closed', merged: true } }, T0 + 90 * MIN)).toEqual({ done: true })
  expect(decide(C, { kind: 'pr', pr: { state: 'closed', merged: false } }, T0 + MIN)).toEqual({ done: true })
  expect(decide(C, { kind: 'error' }, T0)).toEqual({ done: false, patch: { errors: 1 } })
  expect(decide({ ...C, errors: 4 }, { kind: 'error' }, T0)).toEqual({ done: true })
})

test('GitHub replies are read; unreadable ones are not mistaken for facts', () => {
  expect(parsePr(JSON.stringify({ state: 'open', merged: false, title: 't', auto_merge: { merge_method: 'squash' }, mergeable_state: 'blocked' })))
    .toEqual({ state: 'open', merged: false, title: 't', autoMerge: true, mergeableState: 'blocked' })
  expect(parsePr(JSON.stringify({ state: 'closed', merged_at: '2026-11-05T16:40:00Z' }))!.merged).toBe(true)
  expect(parsePr('not json')).toBeUndefined()
  expect(parsePr('{"state":""}')).toBeUndefined()
  expect(parsePr(JSON.stringify({ state: 'open', merged: false, merged_at: '' }))!.merged).toBe(false)
  expect(parsePr(JSON.stringify({ state: 'open', merged: false, merged_at: null }))!.merged).toBe(false)
  expect(parseCheckRuns(JSON.stringify({ check_runs: [{ name: 'a', status: 'QUEUED', conclusion: null }] }))).toEqual([{ name: 'a', status: 'queued', conclusion: null }])
  expect(parseCheckRuns('{}')).toBeUndefined()
  expect(summariseRuns(undefined)).toContain('NOT CHECKED')
  expect(summariseRuns([])).toContain('none registered')
  expect(prNumberFrom('{"number": 2866}')).toBe(2866)
  expect(prNumberFrom('see https://github.com/a/b/pull/12')).toBe(12)
})

test('a report needs every field and a known stage', () => {
  const ok = { subject: 'record 7 picks', stage: 'runner_queue', cause: 'c', evidence: 'e', fix: 'f' }
  expect(readReport({ ...ok, cause_ticket: 'work-2076' }, 'session')).toMatchObject({ causeTicket: 'brand-bridge-media/bbm-work#2076' })
  expect(readReport({ ...ok, cause_ticket: 'JIRA-1' }, 'session')).toContain('cause_ticket must be')
  expect(readReport({ ...ok, cause: ' ' }, 'session')).toContain('missing cause')
  expect(readReport({ ...ok, stage: 'vibes' }, 'session')).toContain('stage must be one of')
  const r = readReport({ ...ok, pr: '#2866', waited_minutes: 76.4, still_waiting: true }, 'operator')
  expect(typeof r).toBe('object')
  expect((r as any).waitedMinutes).toBe(76)
  expect((r as any).source).toBe('operator')
})

test('PR references of every shape resolve to one key', () => {
  const d = { owner: 'brand-bridge-media', repo: 'bbm-infrastructure' }
  expect(normalisePr('brand-bridge-media/bbm-infrastructure#2866')).toBe('brand-bridge-media/bbm-infrastructure#2866')
  expect(normalisePr('https://github.com/brand-bridge-media/bbm-infrastructure/pull/2866')).toBe('brand-bridge-media/bbm-infrastructure#2866')
  expect(normalisePr('#2866', d)).toBe('brand-bridge-media/bbm-infrastructure#2866')
  expect(normalisePr('2866')).toBeUndefined()
  expect(normalisePr(undefined)).toBeUndefined()
})

test('LC-2141: every stage maps to an open GitHub issue; no Jira key is left; the measured clock beats the reported numbers', () => {
  for (const st of STAGES) expect(issueRef(CAUSE_TICKETS[st])).toBeDefined()
  expect(LOG).toBe('brand-bridge-media/bbm-work#2893')
  for (const v of Object.values(CAUSE_TICKETS)) expect(/^(LCH|LC|BBM|LCC)-\d+$/.test(v)).toBe(false)
  const r = readReport({ subject: 'record 7 picks', stage: 'runner_queue', cause: 'queue', evidence: 'ev', fix: 'fx', waited_minutes: 5 }, 'auto') as any
  expect(causeTicketFor(r)).toBe(LOG)
  expect(causeTicketFor({ ...r, causeTicket: 'brand-bridge-media/bbm-work#418' })).toBe('brand-bridge-media/bbm-work#418')
  const now = T0 + 76 * MIN
  expect(timing(r, C, now)).toEqual({ startedAt: T0, waited: 76, measured: true })
  expect(timing(r, undefined, now)).toEqual({ waited: 5, measured: false })
  const body = occurrenceBody({ ...r, pr: 'brand-bridge-media/bbm-infrastructure#2866' }, timing(r, C, now), now)
  expect(body.split('\n')[0]).toBe('SLOWNESS OCCURRENCE 2026-11-05T16:35Z | stage runner_queue | waited 76 min (budget 30) | brand-bridge-media/bbm-infrastructure#2866 | auto: PR passed its time budget')
  for (const line of ['- Change: record 7 picks', '- Cause: queue', '- Evidence: ev', '- Fix / note: fx', `log ${LOG}`]) expect(body).toContain(line)
})

test('LC-2141: cause_ticket takes a GitHub issue in any common spelling and refuses a Jira key', () => {
  const base = { subject: 's', stage: 'train_wait', cause: 'c', evidence: 'e', fix: 'f' }
  const ok = (v: string) => (readReport({ ...base, cause_ticket: v }, 'session') as any).causeTicket
  expect(ok('brand-bridge-media/bbm-work#418')).toBe('brand-bridge-media/bbm-work#418')
  expect(ok('bbm-health-issues#12')).toBe('brand-bridge-media/bbm-health-issues#12')
  expect(ok('WORK-418')).toBe('brand-bridge-media/bbm-work#418')
  expect(ok('health-7')).toBe('brand-bridge-media/bbm-health-issues#7')
  expect(ok('https://github.com/brand-bridge-media/bbm-work/issues/9')).toBe('brand-bridge-media/bbm-work#9')
  for (const bad of ['LC-2076', 'LCH-697', '#418', 'nonsense', 'https://evil.example/github.com/a/b/issues/1', 'https://notgithub.com/a/b/issues/1']) {
    const out = readReport({ ...base, cause_ticket: bad }, 'session')
    expect(typeof out).toBe('string')
    expect(String(out)).toContain('GitHub issue')
  }
  expect(issueUrl(issueRef(LOG)!)).toBe('https://github.com/brand-bridge-media/bbm-work/issues/2893')
})

test('/slow quotes the operator and never asks for a new ticket', () => {
  expect(operatorAsk('7 picks stuck')).toContain('"7 picks stuck"')
  expect(operatorAsk('')).toContain('not described')
  expect(operatorAsk('x')).toContain('never a new ticket')
})

test('LCH-720: a closed cause owner sends the occurrence to the log, with a note; open or unreadable keeps the owner', () => {
  const own = 'brand-bridge-media/bbm-work#418'
  expect(routeOccurrence(own, 'open')).toEqual({ ticket: own })
  const closed = routeOccurrence(own, 'closed')
  expect(closed.ticket).toBe(LOG)
  expect(closed.note).toContain(`cause owner ${own} is closed`)
  expect(closed.note).toContain('CAUSE_TICKETS')
  expect(routeOccurrence(own, 'CLOSED').ticket).toBe(LOG)
  const unread = routeOccurrence(own, undefined)
  expect(unread.ticket).toBe(own)
  expect(unread.note).toContain('NOT CHECKED')
  expect(routeOccurrence(LOG, undefined)).toEqual({ ticket: LOG })
  expect(issueStateFrom('{"number":418,"state":"closed"}')).toBe('closed')
  expect(issueStateFrom('{"state":"OPEN"}')).toBe('open')
  expect(issueStateFrom('{"state":"merged"}')).toBeUndefined()
  expect(issueStateFrom('not json')).toBeUndefined()
  expect(issueStateFrom(undefined)).toBeUndefined()
  const r = readReport({ subject: 's', stage: 'runner_queue', cause: 'c', evidence: 'e', fix: 'f' }, 'session') as any
  const now = T0 + 40 * MIN
  expect(occurrenceBody(r, timing(r, C, now), now, closed.note)).toContain(`- Routing: cause owner ${own} is closed`)
  expect(occurrenceBody(r, timing(r, C, now), now)).not.toContain('Routing')
})

// LC-2141: the occurrence is one GitHub issue comment; Jira is never called.
test('the report writes ONE add_issue_comment on the log and never calls Jira', async ($: any, on: any) => {
  const calls: { server: string, tool: string, args: any }[] = []
  on('clock.now', () => ({ value: T0 }) as any)
  on('mcp.call', (_$: any, e: any) => {
    calls.push({ server: e.server, tool: e.tool, args: e.args })
    return { value: { isError: false, content: [{ type: 'text', text: '{"id":1}' }] } } as any
  })
  const r: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'runner_queue', cause: 'c', evidence: 'e', fix: 'f' })
  expect(String(r.result ?? r.text)).toContain('recorded one occurrence on brand-bridge-media/bbm-work#2893')
  const writes = calls.filter(c => c.tool === 'add_issue_comment')
  expect(writes.length).toBe(1)
  expect(writes[0]!.args).toEqual(expect.objectContaining({ owner: 'brand-bridge-media', repo: 'bbm-work', issue_number: 2893 }))
  expect(String(writes[0]!.args.body).startsWith('SLOWNESS OCCURRENCE ')).toBe(true)
  expect(calls.some(c => /Atlassian|Jira/i.test(c.server + c.tool))).toBe(false)
})

test('a closed cause_ticket owner is read first and the comment lands on the log through the same connector', async ($: any, on: any) => {
  const calls: { server: string, tool: string, args: any }[] = []
  on('clock.now', () => ({ value: T0 }) as any)
  on('mcp.call', (_$: any, e: any) => {
    calls.push({ server: e.server, tool: e.tool, args: e.args })
    if (e.server === 'github') return { value: { isError: true, content: [{ type: 'text', text: 'no such server' }] } } as any
    const text = e.tool === 'issue_read' ? '{"state":"closed"}' : '{"id":2}'
    return { value: { isError: false, content: [{ type: 'text', text }] } } as any
  })
  const r: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'deploy', cause: 'c', evidence: 'e', fix: 'f', cause_ticket: 'WORK-418' })
  expect(String(r.result ?? r.text)).toContain('bbm-work#2893')
  const read = calls.find(c => c.tool === 'issue_read' && c.server === 'GitHub_Custom')!
  expect(read.args).toEqual(expect.objectContaining({ repo: 'bbm-work', issue_number: 418 }))
  const writes = calls.filter(c => c.tool === 'add_issue_comment')
  expect(writes.length).toBe(1)
  expect(writes[0]!.server).toBe('GitHub_Custom')
  expect(writes[0]!.args.issue_number).toBe(2893)
  expect(String(writes[0]!.args.body)).toContain('- Routing: cause owner brand-bridge-media/bbm-work#418 is closed')
})

test('when no connector takes the comment, the session gets the full body and the gh fallback, never a new issue', async ($: any, on: any) => {
  on('clock.now', () => ({ value: T0 }) as any)
  on('mcp.call', () => ({ value: { isError: true, content: [{ type: 'text', text: 'no such server' }] } }) as any)
  on('process.run', () => ({ value: { exitCode: 1, stdout: '', stderr: 'gh: denied (HTTP 403)' } }) as any)
  const r: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'other', cause: 'c', evidence: 'e', fix: 'f' })
  const out = String(r.result ?? r.text)
  expect(out).toContain('GitHub did not take the occurrence')
  expect(out).toContain('denied')
  expect(out).toContain('repos/brand-bridge-media/bbm-work/issues/2893/comments')
  expect(out).toContain('SLOWNESS OCCURRENCE ')
})

test('a write that fails on the connector that answered the read falls through to the other one, once', async ($: any, on: any) => {
  const calls: { server: string, tool: string }[] = []
  on('clock.now', () => ({ value: T0 }) as any)
  on('mcp.call', (_$: any, e: any) => {
    calls.push({ server: e.server, tool: e.tool })
    if (e.tool === 'issue_read') return { value: { isError: false, content: [{ type: 'text', text: '{"state":"open"}' }] } } as any
    if (e.server === 'github') return { value: { isError: true, content: [{ type: 'text', text: 'rate limited' }] } } as any
    return { value: { isError: false, content: [{ type: 'text', text: '{"id":3}' }] } } as any
  })
  const r: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'deploy', cause: 'c', evidence: 'e', fix: 'f', cause_ticket: 'WORK-418' })
  expect(String(r.result ?? r.text)).toContain('recorded one occurrence on brand-bridge-media/bbm-work#418')
  const writes = calls.filter(c => c.tool === 'add_issue_comment').map(c => c.server)
  expect(writes).toEqual(['github', 'GitHub_Custom'])
})

// bbm-work#3159: project threads open PRs with `gh api`, have no GitHub connector, and subscribe to the PR right after.
const SUBSCRIBE = { tool: 'mcp__claude-code-remote__subscribe_pr_activity', owner: 'brand-bridge-media', repo: 'bbm-infrastructure', pullNumber: 7 }
const prJson = (createdAt: number, more = {}) => JSON.stringify({ number: 7, state: 'open', merged: false, mergeable_state: 'blocked', created_at: new Date(createdAt).toISOString(), ...more })

test('freshlyOpened: only an open PR younger than one budget starts a clock', () => {
  expect(freshlyOpened(prJson(T0 - MIN), T0)).toBe(T0 - MIN)
  expect(freshlyOpened(prJson(T0 - BUDGET_MS + 1000), T0)).toBe(T0 - BUDGET_MS + 1000)
  expect(freshlyOpened(prJson(T0 - BUDGET_MS), T0)).toBeUndefined() // opened elsewhere, only watched here
  expect(freshlyOpened(prJson(T0 - MIN, { state: 'closed' }), T0)).toBeUndefined()
  for (const t of ['', 'not json', '[]', '{"state":"open"}', '{"state":"open","created_at":"soon"}', '{"state":"open","created_at":5}']) {
    expect(freshlyOpened(t, T0)).toBeUndefined()
  }
})

test('a PR opened with gh api gets a clock, is read with gh, and the occurrence is written with gh', async ($: any, on: any) => {
  const runs: string[][] = []
  let now = T0
  on('clock.now', () => ({ value: now }) as any)
  on('mcp.call', () => ({ value: { isError: true, content: [{ type: 'text', text: 'no such server' }] } }) as any)
  on('process.run', (_$: any, e: any) => {
    if (e.argv[2] === 'repos/brand-bridge-media/bbm-infrastructure/pulls/7') return { value: { exitCode: 0, stdout: prJson(T0 - 2 * MIN), stderr: '' } } as any
    runs.push(e.argv)
    return { value: { exitCode: 0, stdout: '{"id":9}', stderr: '' } } as any
  })
  on('tool.call', (_$: any, e: any) => (e.tool === SUBSCRIBE.tool ? { result: 'Subscribed', text: 'Subscribed' } : undefined) as any)
  const ran: any = await $.tool.call(SUBSCRIBE)
  expect(ran.text).toBe('Subscribed')
  now = T0 + 42 * MIN
  const body = 'x"; $(rm -rf /)'
  const r: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'runner_queue', cause: body, evidence: 'e', fix: 'f', pr: 'https://github.com/brand-bridge-media/bbm-infrastructure/pull/7' })
  expect(String(r.result ?? r.text)).toContain('recorded one occurrence on brand-bridge-media/bbm-work#2893')
  expect(runs.length).toBe(1)
  expect(runs[0]!.slice(0, 5)).toEqual(['gh', 'api', '-X', 'POST', 'repos/brand-bridge-media/bbm-work/issues/2893/comments'])
  expect(runs[0]![6]).toContain('waited 44 min') // counted from the PR's own created_at, not from the subscribe
  expect(runs[0]![6]).toContain(body) // one argument, untouched by any shell
  // the same PR is one occurrence
  const again: any = await $.tool.call({ tool: 'mcp__slowness-report__report', subject: 's', stage: 'runner_queue', cause: 'c', evidence: 'e', fix: 'f', pr: 'brand-bridge-media/bbm-infrastructure#7' })
  expect(String(again.result ?? again.text)).toContain('already recorded')
  expect(runs.length).toBe(1)
})

test('past its budget, a gh-opened PR is read with gh and wakes the session once', async ($: any, on: any) => {
  const clock = mock.clock(on, { now: T0 })
  const paths: string[] = []
  const wakes: string[] = []
  on('prompt.submit', (_$: any, e: any) => { wakes.push(e.text); return { text: e.text } as any })
  on('ui.toast', () => ({ value: undefined }) as any)
  on('process.run', (_$: any, e: any) => {
    paths.push(e.argv[2])
    const stdout = e.argv[2].includes('check-runs') ? '{"check_runs":[{"name":"quick","status":"queued","conclusion":null}]}' : prJson(T0)
    return { value: { exitCode: 0, stdout, stderr: '' } } as any
  })
  on('tool.call', (_$: any, e: any) => (e.tool === SUBSCRIBE.tool ? { result: 'Subscribed', text: 'Subscribed' } : undefined) as any)
  await $.tool.call(SUBSCRIBE)
  await $.tool.call(SUBSCRIBE) // subscribing twice is one clock
  await clock.advance(BUDGET_MS + 7 * MIN)
  expect(paths).toContain('repos/brand-bridge-media/bbm-infrastructure/pulls/7')
  expect(paths).toContain('repos/brand-bridge-media/bbm-infrastructure/commits/refs%2Fpull%2F7%2Fhead/check-runs?per_page=100')
  expect(wakes.length).toBe(1)
  expect(wakes[0]).toContain('1 queued (quick)')
})

test('subscribing to an old PR, or a subscribe that fails, starts no clock', async ($: any, on: any) => {
  const clock = mock.clock(on, { now: T0 })
  const wakes: string[] = []
  let fail = false
  on('prompt.submit', (_$: any, e: any) => { wakes.push(e.text); return { text: e.text } as any })
  on('ui.toast', () => ({ value: undefined }) as any)
  on('process.run', () => ({ value: { exitCode: 0, stdout: prJson(fail ? T0 : T0 - 2 * BUDGET_MS), stderr: '' } }) as any)
  on('tool.call', (_$: any, e: any) => (e.tool === SUBSCRIBE.tool ? { result: 'x', text: 'x', isError: fail } : undefined) as any)
  await $.tool.call(SUBSCRIBE)
  fail = true
  await $.tool.call({ ...SUBSCRIBE, pullNumber: 8 })
  await clock.advance(BUDGET_MS + 7 * MIN)
  expect(wakes.length).toBe(0)
})
