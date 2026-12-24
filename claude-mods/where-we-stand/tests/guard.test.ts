import { test, expect } from 'claude-code/testing'

import { world, ISSUE, DIAG, TICKET_TRIGGER, DIAG_TRIGGER } from './fixture'

// The logic (what triggers, what each source says, the verdict) is tested by the .py files' own --selftest
// (claude-mods.yml runs them). These tests pin the plumbing: when a lookup runs, what it reads, how many
// cards a session gets, and that no failure ever reaches the tool call.

test('a trigger runs the lookup and the card rides on the tool result, prefixed and toasted', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], prs: [694] })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  expect(r.context[0]).toMatch(/^\[mod:where-we-stand\] WHERE WE STAND — x/)
  expect(w.toasts).toEqual(['[mod:where-we-stand] card for WORK-1345: conflict'])
  const render = w.cmds.find(c => c.cmd === 'render')
  expect(Object.keys(render.evidence).sort()).toEqual(['github', 'jira', 'knowledge', 'production'])
  expect(render.tickets).toEqual(['WORK-1345'])
  // discover runs twice: once for the tickets to read, once more with their comments for the PRs to check.
  const looks = w.cmds.filter(c => c.cmd === 'discover')
  expect(looks).toHaveLength(2)
  expect(looks[0].jira).toBeUndefined()
  expect(looks[1].jira).toBeDefined()
  expect(w.mcp.some(m => m.tool === 'pull_request_read' && m.args.pullNumber === 694 && m.args.owner === 'brand-bridge-media')).toBe(true)
})

test('every query the lookup sends is read-only SQL built by the Python side', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'] })
  await $.tool.call(ISSUE)
  const sent = w.mcp.filter(m => m.tool === 'execute_sql').map(m => m.args.query)
  expect(sent).toEqual(['SQL:knowledge', 'SQL:production'])
  expect(w.mcp.every(m => ['execute_sql', 'list_edge_functions', 'issue_read', 'pull_request_read'].includes(m.tool))).toBe(true)
})

test('an issue is read once, before the knowledge read, from its own repo and with its LAST page of comments', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345', 'HEALTH-7', 'LC-9'], comments: 230, aliases: ['LC-1345'], like: 'Fix the slow queue' })
  await $.tool.call(ISSUE)
  const reads = w.mcp.filter(m => m.tool === 'issue_read').map(m => m.args)
  expect(reads).toEqual([
    { owner: 'brand-bridge-media', repo: 'bbm-work', issue_number: 1345, method: 'get' },
    { owner: 'brand-bridge-media', repo: 'bbm-work', issue_number: 1345, method: 'get_comments', perPage: 100, page: 3 },
    { owner: 'brand-bridge-media', repo: 'bbm-health-issues', issue_number: 7, method: 'get' },
    { owner: 'brand-bridge-media', repo: 'bbm-health-issues', issue_number: 7, method: 'get_comments', perPage: 100, page: 3 },
  ])
  expect(w.mcp[0].tool).toBe('issue_read')
  // The knowledge read is also told the retired key and the title, so an old lesson is found from a new issue.
  const k = w.cmds.find(c => c.cmd === 'sql_knowledge')
  expect(k.tickets).toEqual(['WORK-1345', 'LC-1345'])
  expect(k.like).toBe('Fix the slow queue')
})

test('an issue with no comments is not asked for them', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], comments: 0 })
  await $.tool.call(ISSUE)
  expect(w.mcp.filter(m => m.tool === 'issue_read').map(m => m.args.method)).toEqual(['get'])
})

test('a topic gets one card per session', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER })
  const first: any = await $.tool.call(DIAG)
  const again: any = await $.tool.call(DIAG)
  expect(first.context).toHaveLength(1)
  expect(again.context).toBeUndefined()
  expect(w.cmds.filter(c => c.cmd === 'render')).toHaveLength(1)
})

test('three cards per session, then nothing', async ($: any, on: any) => {
  const topic = (n: string) => ({ kind: 'diagnosis', topic: n, tickets: [], terms: [n] })
  world(on, { triggers: ['aa-1', 'bb-2', 'cc-3', 'dd-4'].map(topic) })
  const out: any[] = []
  for (let i = 0; i < 4; i++) out.push(await $.tool.call(DIAG))
  expect(out.map(r => (r.context ?? []).length)).toEqual([1, 1, 1, 0])
})

test('a topic the session already read in the knowledge tables is not carded', async ($: any, on: any) => {
  const w = world(on, { triggers: [{ seen: ['catalog-ingest'] }, DIAG_TRIGGER] })
  await $.tool.call({ ...DIAG, query: "select * from knowledge_memories where 'catalog-ingest' = any(topics)" })
  const r: any = await $.tool.call(DIAG)
  expect(r.context).toBeUndefined()
  expect(w.mcp).toHaveLength(0)
})

test('a call that is not a trigger reads nothing', async ($: any, on: any) => {
  const w = world(on, { trigger: {} })
  const r: any = await $.tool.call(DIAG)
  expect(r.context).toBeUndefined()
  expect(w.mcp).toHaveLength(0)
  expect(w.toasts).toHaveLength(0)
})

test('one failing source does not stop the card; it reaches the Python side as an error', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], failIssue: true })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  const parsed = w.cmds.find(c => c.cmd === 'parse_issues')
  expect(parsed.items).toEqual([{ key: 'WORK-1345', error: 'issue_read returned an error' }])
  expect(w.cmds.find(c => c.cmd === 'parse_knowledge').rows).toBeDefined()
})

test('a failed knowledge read is passed on as an error, not hidden', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER, failSql: 'SQL:knowledge' })
  const r: any = await $.tool.call(DIAG)
  expect(r.context).toHaveLength(1)
  expect(w.cmds.find(c => c.cmd === 'parse_knowledge').error).toBe('execute_sql returned an error')
})

test('a Python failure, or silence, leaves the tool result untouched', async ($: any, on: any) => {
  world(on, { throwProcess: true })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toBeUndefined()
  expect(r.result).toBe('ok')
})

test('no card from the renderer means no context and no toast', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER, noCard: true })
  const r: any = await $.tool.call(DIAG)
  expect(r.context).toBeUndefined()
  expect(w.toasts).toHaveLength(0)
})

test('the mod ignores tools it does not hook', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER })
  await $.tool.call({ tool: 'Bash', command: 'ls' } as any)
  // The only thing it does on any tool call is look at the branch once (for the session's own ticket).
  expect(w.cmds.map(c => c.cmd)).toEqual(['branch_ticket'])
})

const BASH = { tool: 'Bash', command: 'ls' } as any

// $.mcp.call does not exist yet in classic.SessionStart ("no session is bound in this process"), so the session's
// own ticket is carded on the first tool call instead (LC-1893, second live finding, 2026-10-22).
test('the session\'s own ticket (from its branch) gets a card on the first tool call, once', async ($: any, on: any) => {
  const w = world(on, { branch: 'work1893-where-we-stand', ownTicket: 'WORK-1893' })
  const first: any = await $.tool.call(BASH)
  expect(first.context).toHaveLength(1)
  expect(first.context[0]).toMatch(/^\[mod:where-we-stand\] WHERE WE STAND/)
  expect(w.cmds.find(c => c.cmd === 'branch_ticket').branch).toBe('work1893-where-we-stand')
  expect(w.cmds.find(c => c.cmd === 'sql_knowledge').tickets).toEqual(['WORK-1893'])
  const second: any = await $.tool.call(BASH)
  expect(second.context).toBeUndefined()
  expect(w.cmds.filter(c => c.cmd === 'render')).toHaveLength(1)
})

test('session start itself reads nothing: the MCP is not mounted yet', async ($: any, on: any) => {
  const w = world(on, { branch: 'work1893-where-we-stand', ownTicket: 'WORK-1893' })
  on('classic.SessionStart', () => ({}))
  const r: any = await $.classic.SessionStart({})
  expect(r.additionalContext).toBeUndefined()
  expect(w.mcp).toHaveLength(0)
  expect(w.cmds).toHaveLength(0)
})

test('a branch that names no ticket gets no card and no reads', async ($: any, on: any) => {
  const w = world(on, { branch: 'main' })
  const r: any = await $.tool.call(BASH)
  expect(r.context).toBeUndefined()
  expect(w.mcp).toHaveLength(0)
})

test('the session ticket is not carded a second time by a later read of it', async ($: any, on: any) => {
  const w = world(on, { ownTicket: 'WORK-1345', trigger: TICKET_TRIGGER })
  await $.tool.call(BASH)
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toBeUndefined()
  expect(w.cmds.filter(c => c.cmd === 'render')).toHaveLength(1)
})

test('the own-ticket card is tried once per load, so a broken lookup does not retry on every tool call', async ($: any, on: any) => {
  const w = world(on, { ownTicket: 'WORK-1345', tools: ['Bash'], servers: [] })
  const a: any = await $.tool.call(BASH)
  const b: any = await $.tool.call(BASH)
  expect(a.context).toHaveLength(1)
  expect(a.context[0]).toMatch(/could not read the database/)
  expect(b.context).toBeUndefined()
  expect(w.mcp.filter(m => m.tool === 'execute_sql')).toHaveLength(2)
})

test('the lookup tool answers on demand, and is not held to the three-card limit', async ($: any, on: any) => {
  const w = world(on)
  const out: any[] = []
  for (const n of ['a-1', 'b-2', 'c-3', 'd-4', 'e-5']) out.push(await $.tool.call({ tool: 'mcp__where-we-stand__lookup', terms: [n] } as any))
  expect(out.every(r => /^\[mod:where-we-stand\] WHERE WE STAND/.test(r.result))).toBe(true)
  expect(w.cmds.filter(c => c.cmd === 'render')).toHaveLength(5)
})

test('LCH-554: the lookup tool takes PR numbers alone, reads only those PRs, and records them so the gate sees them covered', async ($: any, on: any) => {
  const w = world(on)
  on('classic.Stop', () => ({}))
  const r: any = await $.tool.call({ tool: 'mcp__where-we-stand__lookup', prs: [2065, 2066] } as any)
  expect(r.result).toMatch(/^\[mod:where-we-stand\] WHERE WE STAND/)
  expect(w.mcp.map(m => [m.tool, m.args.pullNumber])).toEqual([['pull_request_read', 2065], ['pull_request_read', 2066]])
  expect(w.cmds.some(c => c.cmd === 'sql_knowledge' || c.cmd === 'sql_production')).toBe(false)
  const done = w.cmds.filter(c => c.cmd === 'render')
  expect(done).toHaveLength(1)
  w.cmds.length = 0
  await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(w.cmds.find(c => c.cmd === 'gate').cards).toEqual([{ topic: '#2065 #2066', tickets: [], terms: [], prs: [2065, 2066], at: expect.any(Number) }])
})

test('the lookup tool refuses an empty request instead of reading everything', async ($: any, on: any) => {
  const w = world(on)
  const r: any = await $.tool.call({ tool: 'mcp__where-we-stand__lookup' } as any)
  expect(r.result).toMatch(/^\[mod:where-we-stand\] Give at least one/)
  expect(w.mcp).toHaveLength(0)
})

test('every card is recorded for the gate: the tickets it read, the terms it searched, the PRs it checked', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345', 'WORK-1307'], prs: [694, 770] })
  on('classic.Stop', () => ({}))
  await $.tool.call(ISSUE)
  w.cmds.length = 0
  await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  const gate = w.cmds.find(c => c.cmd === 'gate')
  expect(gate.cards).toEqual([{ topic: 'WORK-1345', tickets: ['WORK-1345', 'WORK-1307'], terms: [], prs: [694, 770], at: expect.any(Number) }])
  expect(gate.transcript_path).toBe('/t.jsonl')
})

test('the gate blocks a reply that states a status with no card, prefixed and toasted', async ($: any, on: any) => {
  const BLOCK = '[mod:where-we-stand] This reply states a status with no where-we-stand card for: LC-9.'
  const w = world(on, { gate: { block: BLOCK } })
  on('classic.Stop', () => ({}))
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBe(BLOCK)
  expect(w.toasts).toEqual([BLOCK])
})

test('the gate lets a covered reply, and the stop after a block, through', async ($: any, on: any) => {
  const w = world(on, { gate: {} })
  on('classic.Stop', () => ({ ok: true }) as any)
  const r: any = await $.classic.Stop({ stop_hook_active: true, transcript_path: '/t.jsonl' })
  expect(r.block).toBeUndefined()
  expect(w.toasts).toHaveLength(0)
  expect(w.cmds.find(c => c.cmd === 'gate').stop_hook_active).toBe(true)
})

test('the gate fails open when the checker cannot run', async ($: any, on: any) => {
  world(on, { throwProcess: true })
  on('classic.Stop', () => ({ ok: true }) as any)
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBeUndefined()
})

test('a lookup that produced no card does not silence the topic: it is retried once, then left alone', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER, noCard: true })
  const out: any[] = []
  for (let i = 0; i < 4; i++) out.push(await $.tool.call(DIAG))
  expect(out.every(r => r.context === undefined)).toBe(true)
  expect(w.cmds.filter(c => c.cmd === 'render')).toHaveLength(2)
})

test('a topic whose first lookup failed gets its card on the retry', async ($: any, on: any) => {
  const w = world(on, { trigger: DIAG_TRIGGER })
  w.fail.noCardOnce = true
  const first: any = await $.tool.call(DIAG)
  const second: any = await $.tool.call(DIAG)
  expect(first.context).toBeUndefined()
  expect(second.context).toHaveLength(1)
})

// LC-1893, first live use (2026-10-22): the cloud session's Supabase server is named by a UUID, not "Supabase".
const UUID = 'e7e41b6a-ef56-40bb-bd5c-aaf60ce61677'
const CLOUD_TOOLS = [
  `mcp__${UUID}__execute_sql`, `mcp__${UUID}__list_edge_functions`,
  'mcp__github__pull_request_read', 'mcp__c9c1c9aa-de9c-4160-bd11-77995d6091c0__pull_request_read',
  'mcp__where-we-stand__lookup', 'Bash',
]

test('the Supabase and GitHub servers are found from the session\'s own tools, not assumed by name', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], prs: [694], tools: CLOUD_TOOLS, servers: [UUID, 'github', 'c9c1c9aa-de9c-4160-bd11-77995d6091c0'] })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  expect(r.context[0]).not.toMatch(/could not read the database/)
  expect(w.mcp.filter(m => m.tool === 'execute_sql').every(m => m.server === UUID)).toBe(true)
  expect(w.mcp.filter(m => m.tool === 'pull_request_read').every(m => m.server === 'github')).toBe(true)
})

test('a configured server name that exists wins over another that also offers the tool', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], prs: [694], tools: CLOUD_TOOLS, servers: [UUID, 'github', 'c9c1c9aa-de9c-4160-bd11-77995d6091c0'] })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  expect(w.mcp.some(m => m.tool === 'pull_request_read' && m.server === 'c9c1c9aa-de9c-4160-bd11-77995d6091c0')).toBe(false)
})

test('a database that cannot be reached gives ONE line, no card, no ledger entry, and the gate stands down', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'], prs: [694], tools: ['Bash'], servers: [], gate: { block: '[mod:where-we-stand] blocked' } })
  on('classic.Stop', () => ({ ok: true }) as any)
  const first: any = await $.tool.call(ISSUE)
  expect(first.context).toHaveLength(1)
  expect(first.context[0]).toMatch(/^\[mod:where-we-stand\] The lookup could not read the database from the hook \(.+\); no card\./)
  expect(first.context[0]).not.toMatch(/WHERE WE STAND|RECEIPTS/)
  expect(w.cmds.some(c => c.cmd === 'render')).toBe(false)
  // knowledge and production were tried, then nothing more: no GitHub PR, no function list.
  expect(w.mcp.map(m => m.tool)).toEqual(['issue_read', 'execute_sql', 'execute_sql'])
  const stop: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(stop.block).toBeUndefined()
  expect(w.cmds.some(c => c.cmd === 'gate')).toBe(false)
})

test('a broken lookup nudges once per session, then stays quiet', async ($: any, on: any) => {
  world(on, { triggers: [TICKET_TRIGGER, DIAG_TRIGGER], tools: ['Bash'], servers: [] })
  const a: any = await $.tool.call(ISSUE)
  const b: any = await $.tool.call(DIAG)
  expect(a.context).toHaveLength(1)
  expect(b.context).toBeUndefined()
})

test('the lookup tool says the same one line when the database is out of reach', async ($: any, on: any) => {
  world(on, { tools: ['Bash'], servers: [] })
  const r: any = await $.tool.call({ tool: 'mcp__where-we-stand__lookup', tickets: ['WORK-1345'] } as any)
  expect(r.result).toMatch(/^\[mod:where-we-stand\] The lookup could not read the database/)
})

test('an explicit lookup that finds the database unreachable also stands the gate down', async ($: any, on: any) => {
  const w = world(on, { tools: ['Bash'], servers: [], gate: { block: '[mod:where-we-stand] blocked' } })
  on('classic.Stop', () => ({ ok: true }) as any)
  await $.tool.call({ tool: 'mcp__where-we-stand__lookup', tickets: ['WORK-1345'] } as any)
  expect((await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' }) as any).block).toBeUndefined()
  expect(w.cmds.some(c => c.cmd === 'gate')).toBe(false)
})

// LC-1907: a decision the newest comment still calls open is compared with production (second read), and the card's answer
// is kept in the ledger so the NEEDS YOU guard can read it.
const MOOT = { verdict: 'BLOCK', reason: 'x', tickets: { 'WORK-1755': 'open decision on WORK-1755 may be moot: best-kid-pet-friendly-sofas published 2026-10-21 after it was raised (comment 122959, 2026-10-10)' } }

test('an open decision triggers a second, read-only production read for the runs and slugs it names, passed to the card as moot_production', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true })
  await $.tool.call(ISSUE)
  const q = w.cmds.filter(c => c.cmd === 'sql_production')
  expect(q).toHaveLength(2)
  expect(q[1].refs).toEqual({ runs: ['f312eb7b'], slugs: ['best-kid-pet-friendly-sofas'] })
  expect(w.cmds.find(c => c.cmd === 'moot_refs').jira).toBeDefined()
  expect(Object.keys(w.cmds.find(c => c.cmd === 'render').evidence).sort()).toEqual(['github', 'jira', 'knowledge', 'moot_production', 'production'])
  expect(w.mcp.every(m => ['execute_sql', 'list_edge_functions', 'issue_read', 'pull_request_read'].includes(m.tool))).toBe(true)
})

test('moot_refs answering nothing is a failed read (NOT CHECKED on the card), never "no open decision"', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootRefsBroken: true })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  const ev = w.cmds.find(c => c.cmd === 'render').evidence
  expect(ev.moot_production).toEqual({ ok: false, error: 'moot_refs returned no answer' })
  expect(w.cmds.filter(c => c.cmd === 'sql_production')).toHaveLength(1)
})

// ONE success path: once an open decision exists, every outcome other than well-formed evidence is a failed read (NOT CHECKED).
for (const [label, ev] of [['null', null], ['an empty object', {}], ['ok without row lists', { ok: true }], ['ok false', { ok: false, error: 'x' }], ['a string', 'garbage'], ['ok as a string', { ok: 'yes', articles: [], runs: [] }]] as const) {
  test(`parse_production answering ${label} for the moot read reaches the card as a failed read`, async ($: any, on: any) => {
    const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true, mootEvidence: ev })
    const r: any = await $.tool.call(ISSUE)
    expect(r.context).toHaveLength(1)
    const sent = w.cmds.find(c => c.cmd === 'render').evidence.moot_production
    expect(sent.ok).toBe(false)
    expect(typeof sent.error).toBe('string')
  })
}

test('a well-formed moot read is passed through untouched', async ($: any, on: any) => {
  const good = { ok: true, articles: [{ slug: 'a-b-c' }], runs: [] }
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true, mootEvidence: good })
  await $.tool.call(ISSUE)
  expect(w.cmds.find(c => c.cmd === 'render').evidence.moot_production).toEqual(good)
})

test('a throw anywhere in the moot read is a failed read, not silence', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true, throwMootSql: true })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  const sent = w.cmds.find(c => c.cmd === 'render').evidence.moot_production
  expect(sent.ok).toBe(false)
  expect(typeof sent.error).toBe('string')
})

test('no open decision, no second read', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1345'] })
  await $.tool.call(ISSUE)
  expect(w.cmds.filter(c => c.cmd === 'sql_production')).toHaveLength(1)
  expect(Object.keys(w.cmds.find(c => c.cmd === 'render').evidence)).not.toContain('moot_production')
})

test('a failed moot read reaches the card as an error, not as silence', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true, failSql: 'SQL:production' })
  const r: any = await $.tool.call(ISSUE)
  expect(r.context).toHaveLength(1)
  const parses = w.cmds.filter(c => c.cmd === 'parse_production')
  expect(parses).toHaveLength(2)
  expect(parses[1].error).toBe('execute_sql returned an error')
})

test('the ledger keeps what the NEEDS YOU guard needs: when the card was made and what decision_moot said', async ($: any, on: any) => {
  const w = world(on, { trigger: TICKET_TRIGGER, tickets: ['WORK-1755'], mootNeeded: true, moot: MOOT })
  on('classic.Stop', () => ({}))
  await $.tool.call(ISSUE)
  w.cmds.length = 0
  await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  const card = w.cmds.find(c => c.cmd === 'gate').cards[0]
  expect(card.moot).toEqual(MOOT)
  expect(typeof card.at).toBe('number')
})

test('a NEEDS YOU reply naming a moot decision is blocked, prefixed and toasted; the moot re-block is counted and handed back to the checker', async ($: any, on: any) => {
  const BLOCK = '[mod:where-we-stand] NEEDS YOU guard: this reply puts WORK-1755 to the operator as an open decision, but the where-we-stand decision_moot check says it may be moot: x.'
  const w = world(on, { gate: { block: BLOCK } })
  on('classic.Stop', () => ({}))
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBe(BLOCK)
  expect(w.toasts).toHaveLength(1)
  expect(w.toasts[0]).toMatch(/^\[mod:where-we-stand\] NEEDS YOU guard: this reply puts WORK-1755/)
  await $.classic.Stop({ stop_hook_active: true, transcript_path: '/t.jsonl' })
  const gates = w.cmds.filter(c => c.cmd === 'gate')
  expect(gates.map(g => g.moot_blocks)).toEqual([0, 1])
})

// LCH-663 (option 1): a NEEDS YOU banner asking for the bbm-approver approval is held while another required check is not green.
test('a T2 approval ask reads the PR head and its checks, and a block from wws_t2_order is returned, toasted and counted', async ($: any, on: any) => {
  const BLOCK = '[mod:where-we-stand] NEEDS YOU guard (T2 order, LCH-663): PR #3214 BLOCK (head abc123 red: tests)'
  const w = world(on, { t2Prs: [3214], t2Order: { block: BLOCK } })
  on('classic.Stop', () => ({ ok: true }) as any)
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBe(BLOCK)
  expect(w.toasts).toContain(BLOCK)
  const reads = w.mcp.filter(m => m.tool === 'pull_request_read').map(m => m.args.method)
  expect(reads).toEqual(['get_status', 'get_check_runs'])
  const order = w.cmds.find(c => c.cmd === 't2_order')
  expect(order.t2_evidence['3214']).toEqual({ sha: 'abc123', statuses: [{ context: 'quick', state: 'pending' }], check_runs: [{ name: 'tests', status: 'completed', conclusion: 'failure', id: 1 }] })
  expect(order.moot_blocks).toBe(0)
  expect(w.cmds.some(c => c.cmd === 'gate')).toBe(false)
  await $.classic.Stop({ stop_hook_active: true, transcript_path: '/t.jsonl' })
  expect(w.cmds.filter(c => c.cmd === 't2_order')[1].moot_blocks).toBe(1)
})

test('a reply with no T2 ask makes no GitHub read for it and goes on to the gate', async ($: any, on: any) => {
  const w = world(on, { gate: {} })
  on('classic.Stop', () => ({ ok: true }) as any)
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBeUndefined()
  expect(w.mcp.some(m => m.tool === 'pull_request_read')).toBe(false)
  expect(w.cmds.some(c => c.cmd === 'gate')).toBe(true)
})

test('the T2 order check still runs while the database lookup is broken (it needs only GitHub)', async ($: any, on: any) => {
  const BLOCK = '[mod:where-we-stand] NEEDS YOU guard (T2 order, LCH-663): held'
  const w = world(on, { tools: ['Bash'], servers: [], t2Prs: [12], t2Order: { block: BLOCK } })
  on('classic.Stop', () => ({ ok: true }) as any)
  await $.tool.call({ tool: 'mcp__where-we-stand__lookup', tickets: ['LC-1'] } as any).catch(() => undefined)
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBe(BLOCK)
  expect(w.cmds.find(c => c.cmd === 't2_order').t2_evidence['12'].error).toBeDefined()
})
