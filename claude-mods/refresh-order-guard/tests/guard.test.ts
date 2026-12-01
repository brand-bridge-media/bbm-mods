import { test, expect } from 'claude-code/testing'

import { askOut, ASK_TEXT, carriesHeadingList, inShadow, judge, orderKeys, rpcCalls, sqlCalls, writesOutput } from '../hooks/logic'

// LC-2683. Both directions are tested: the bad case it stops, and the valid cases it must let through (operating
// value 1). Order keys come from a fixture shaped like refresh-spine/work_lists.json.

const RUN = '305eab3b-1111-4111-8111-111111111111'
const LISTS = JSON.stringify({
  lists: {
    a: { jobs: [{ key: 'setup', kind: 'adapter' }, { key: 'keyword_plan', kind: 'order' }, { key: 'headings', kind: 'decision' },
      { key: 'pick_options', kind: 'order' }, { key: 'pick_ready', kind: 'order' }, { key: 'link_check', kind: 'order' }] },
    b: { jobs: [{ key: 'draft_shell', kind: 'order' }, { key: 'draft_cards', kind: 'order' }] },
  },
})
const ORDERS = orderKeys(LISTS)!
const HEADINGS = `Best Overall: Article Sofa; Best for Small Spaces: X; Best Budget: Y; Best Splurge: Z (run ${RUN.slice(0, 8)})`

// --- pure logic

test('order keys are read from the work list as data, every list, kind order only', () => {
  expect([...ORDERS].sort()).toEqual(['draft_cards', 'draft_shell', 'keyword_plan', 'link_check', 'pick_options', 'pick_ready'])
  expect(orderKeys('not json')).toBeUndefined()
  expect(orderKeys(JSON.stringify({ lists: { a: { jobs: [{ key: 'x', kind: 'adapter' }] } } }))).toBeUndefined()
})

test('positional and named SQL arguments are both read', () => {
  const [p] = sqlCalls(`select public.record_refresh_step('${RUN}', 'keyword_plan', 'done', 'hand', 'me')`, ['record_refresh_step'])
  expect(p).toMatchObject({ fn: 'record_refresh_step', key: 'keyword_plan', status: 'done' })
  const [n] = sqlCalls(`select set_refresh_run_job(p_status => 'done', p_run_id => '${RUN}'::uuid, p_job_key => 'pick_ready'::text)`, ['set_refresh_run_job'])
  expect(n).toMatchObject({ key: 'pick_ready', status: 'done' })
  const [h] = sqlCalls(`SELECT mark_hand_work('${RUN}', p_section_id := 'link_check', p_state := 'done', p_note := 'it''s done')`, ['mark_hand_work'])
  expect(h).toMatchObject({ fn: 'mark_hand_work', key: 'link_check', status: 'done' })
})

test('DENY: an order job set to done, by any of the three functions', () => {
  for (const sql of [
    `select public.record_refresh_step('${RUN}', 'keyword_plan', 'done', 'hand', 'claude-thread', 'built headings by hand')`,
    `select set_refresh_run_job('${RUN}', 'pick_options', 'done')`,
    `select mark_hand_work('${RUN}', 'draft_shell', 'done', 'wrote the shell')`,
    `select record_refresh_step(p_run_id => '${RUN}', p_job_key => 'link_check', p_status => 'DONE')`,
  ]) {
    const v = judge(sql, false, ORDERS)
    expect(v.kind).toBe('deny')
    expect((v as any).text).toMatch(/^\[mod:refresh-order-guard\] /)
    expect((v as any).text).toContain('owning')
  }
})

test('DENY: an output written onto an order job, even without done', () => {
  const sql = `select record_refresh_step('${RUN}', 'keyword_plan', 'working', 'hand', 'me', null, null, null, null, null, null, ` +
    `'{"output": {"headings": ["Best Overall"]}}'::jsonb)`
  expect(judge(sql, false, ORDERS).kind).toBe('deny')
  const built = `select set_refresh_run_job('${RUN}', 'pick_ready', 'blocked', null, null, null, null, jsonb_build_object('output', '{}'::jsonb))`
  expect(judge(built, false, ORDERS).kind).toBe('deny')
})

test('DENY: the same write through PostgREST rpc in a shell', () => {
  const cmd = `curl -s -X POST "$SUPABASE_URL/rest/v1/rpc/record_refresh_step" -H "apikey: $K" -d '{"p_run_id":"${RUN}","p_job_key":"keyword_plan","p_status":"done"}'`
  expect(rpcCalls(cmd, ['record_refresh_step'])[0]).toMatchObject({ key: 'keyword_plan', status: 'done' })
  expect(judge(cmd, true, ORDERS).kind).toBe('deny')
})

test('DENY: a decoy JSON object elsewhere in the command does not lend its key (CI review #5007 finding 1)', () => {
  const cmd = `echo '{"p_job_key":"setup","p_status":"working"}' >/dev/null; curl -s -X POST "$SUPABASE_URL/rest/v1/rpc/record_refresh_step" ` +
    `-d '{"p_run_id":"${RUN}","p_job_key":"keyword_plan","p_status":"done"}'`
  expect(judge(cmd, true, ORDERS).kind).toBe('deny')
  // a nested receipt's fields never stand in for the call's own
  const nested = `curl "$U/rest/v1/rpc/set_refresh_run_job" -d '{"p_receipt":{"p_job_key":"keyword_plan"},"p_job_key":"setup","p_status":"done"}'`
  expect(judge(nested, true, ORDERS).kind).toBe('allow')
  const inner = `curl "$U/rest/v1/rpc/record_refresh_step" -d '{"p_job_key":"setup","p_status":"working","p_receipt":{"p_job_key":"keyword_plan","p_status":"done"}}'`
  expect(judge(inner, true, ORDERS).kind).toBe('allow')
  const out = `curl "$U/rest/v1/rpc/set_refresh_run_job" -d '{"p_job_key":"pick_ready","p_status":"working","p_receipt":{"output":{}}}'`
  expect(judge(out, true, ORDERS).kind).toBe('deny')
})

test('DENY: a } inside a JSON string never ends the body (second CI review of #5007, findings 1 and 3)', () => {
  const cmd = `curl "$U/rest/v1/rpc/record_refresh_step" -d '{"p_note":"x}","p_job_key":"keyword_plan","p_status":"done"}'`
  expect(judge(cmd, true, ORDERS).kind).toBe('deny')
  const out = `curl "$U/rest/v1/rpc/set_refresh_run_job" -d '{"p_note":"a}b","p_job_key":"pick_ready","p_status":"working","p_receipt":{"output":1}}'`
  expect(judge(out, true, ORDERS).kind).toBe('deny')
  // not strict JSON (a shell variable): the fallback is quote-aware too
  const shellVar = `curl "$U/rest/v1/rpc/record_refresh_step" -d "{\\"p_run_id\\":$RUN,\\"p_note\\":\\"x}\\",\\"p_job_key\\":\\"keyword_plan\\",\\"p_status\\":\\"done\\"}"`
  expect(judge(shellVar, true, ORDERS).kind).toBe('deny')
  const brace = `curl "$U/rest/v1/rpc/record_refresh_step" -d "{\\"p_run_id\\":$RUN,\\"p_note\\":\\"{\\",\\"p_job_key\\":\\"keyword_plan\\",\\"p_status\\":\\"done\\",\\"p_by\\":\\"}\\"}"`
  expect(judge(brace, true, ORDERS).kind).toBe('deny')
})

test('NOT CHECKED: a computed status on an order job is said out loud (second CI review, finding 2)', () => {
  const v = judge(`select record_refresh_step('${RUN}', 'keyword_plan', lower('DONE'))`, false, ORDERS)
  expect(v.kind).toBe('note')
  expect((v as any).text).toContain('status is not a plain literal')
  // a computed status on a job that is not an order stays silent
  expect(judge(`select record_refresh_step('${RUN}', 'headings', lower('DONE'))`, false, ORDERS).kind).toBe('allow')
})

test('third CI review of #5007: a deny anywhere wins; an unreadable rpc body is NOT CHECKED', () => {
  const real = `-d '{"p_run_id":"${RUN}","p_job_key":"keyword_plan","p_status":"done"}'`
  // decoys before the real body (finding 2)
  for (const decoy of [`'{"output":1}'`, `'{"p_status":"done"}'`]) {
    expect(judge(`echo ${decoy} >/dev/null; curl -s -X POST "$U/rest/v1/rpc/record_refresh_step" ${real}`, true, ORDERS).kind).toBe('deny')
  }
  // a computed status earlier in the same SQL (finding 3)
  const two = `select record_refresh_step('${RUN}', 'keyword_plan', lower('DONE')); select record_refresh_step('${RUN}', 'keyword_plan', 'done')`
  expect(judge(two, false, ORDERS).kind).toBe('deny')
  // the body is a variable (finding 1)
  const v = judge(`curl -s -X POST "$SUPABASE_URL/rest/v1/rpc/record_refresh_step" -d "$BODY"`, true, ORDERS)
  expect(v.kind).toBe('note')
  expect((v as any).text).toContain('request body')
  // a readable body on a job that is not an order stays silent
  expect(judge(`curl "$U/rest/v1/rpc/record_refresh_step" -d '{"p_job_key":"setup","p_status":"working"}'`, true, ORDERS).kind).toBe('allow')
})

test('client libraries and loose literals are read too', () => {
  // supabase-js in a node one-liner
  const js = `node -e "await sb.rpc('record_refresh_step', { p_run_id: run, p_job_key: 'keyword_plan', p_status: 'done' })"`
  expect(judge(js, true, ORDERS).kind).toBe('deny')
  // python requests with a dict (single quotes), a brace inside a string first
  const py = `python3 -c "requests.post(U + '/rest/v1/rpc/mark_hand_work', json={'p_note': 'a}', 'p_section_id': 'pick_ready', 'p_state': 'done'})"`
  expect(judge(py, true, ORDERS).kind).toBe('deny')
  const py2 = `python3 -c "requests.post(U + '/rest/v1/rpc/mark_hand_work', json={'p_run_id': run, 'p_note': '{', 'p_section_id': 'pick_ready', 'p_state': 'done', 'p_by': '}'})"`
  expect(judge(py2, true, ORDERS).kind).toBe('deny')
  // a status with stray spaces is still done
  expect(judge(`select record_refresh_step('${RUN}', 'keyword_plan', ' done ')`, false, ORDERS).kind).toBe('deny')
  // \${VAR} in the URL is not a body, so a readable non-order body stays silent
  expect(judge(`curl "\${SUPABASE_URL}/rest/v1/rpc/record_refresh_step" -d '{"p_job_key":"setup","p_status":"done"}'`, true, ORDERS).kind).toBe('allow')
  // shell variables as the key or the status are unread, so NOT CHECKED, never a silent pass (fourth CI review)
  expect(judge(`curl "$U/rest/v1/rpc/record_refresh_step" -d '{"p_run_id":"${RUN}","p_job_key":"$JOB","p_status":"done"}'`, true, ORDERS).kind).toBe('note')
  expect(judge(`curl "$U/rest/v1/rpc/record_refresh_step" -d '{"p_job_key":"keyword_plan","p_status":"$STATUS"}'`, true, ORDERS).kind).toBe('note')
  expect(judge(`curl "$U/rest/v1/rpc/record_refresh_step" -d "{\\"p_run\\":$R,\\"p_job_key\\":\\"\${JOB}\\",\\"p_status\\":\\"done\\"}"`, true, ORDERS).kind).toBe('note')
  // SQL with every argument a variable cannot be inspected
  expect(judge(`select record_refresh_step(v_run, v_key, v_status)`, false, ORDERS).kind).toBe('note')
})

test('NOT CHECKED: done with a computed job key is said out loud (CI review #5007 finding 2)', () => {
  const v = judge(`select record_refresh_step('${RUN}', current_setting('bbm.job'), 'done')`, false, ORDERS)
  expect(v.kind).toBe('note')
  expect((v as any).text).toContain('not a plain literal')
})

test('ALLOW: a re-send (ready), blocked, skipped or working with no output on an order job', () => {
  for (const status of ['ready', 'blocked', 'skipped', 'working']) {
    expect(judge(`select record_refresh_step('${RUN}', 'keyword_plan', '${status}', 'hand', 'me', 're-send')`, false, ORDERS).kind).toBe('allow')
  }
  expect(judge(`select mark_hand_work('${RUN}', 'pick_ready', 'waived', 'operator waived', 'https://x')`, false, ORDERS).kind).toBe('allow')
})

test('ALLOW: done on a job that is not an order (decision, adapter, unknown)', () => {
  expect(judge(`select record_refresh_step('${RUN}', 'headings', 'done', 'hand', 'me')`, false, ORDERS).kind).toBe('allow')
  expect(judge(`select mark_hand_work('${RUN}', 'setup', 'done', 'ran setup')`, false, ORDERS).kind).toBe('allow')
  // a job named like an order but longer is a different job; draft_pick is an adapter
  expect(judge(`select record_refresh_step('${RUN}', 'keyword_plan_review', 'done')`, false, ORDERS).kind).toBe('allow')
  expect(judge(`select record_refresh_step('${RUN}', 'draft_pick:P-1', 'done')`, false, ORDERS).kind).toBe('allow')
})

test('ALLOW: reads and unrelated SQL', () => {
  expect(judge(`select * from refresh_run_jobs where job_key = 'keyword_plan' and status = 'done'`, false, ORDERS).kind).toBe('allow')
  expect(judge(`select pg_get_functiondef('public.record_refresh_step'::regproc)`, false, ORDERS).kind).toBe('allow')
})

test('NOT CHECKED: no clone means a note, never a silent pass, and never a deny', () => {
  const v = judge(`select record_refresh_step('${RUN}', 'keyword_plan', 'done')`, false, undefined)
  expect(v.kind).toBe('note')
  expect((v as any).text).toMatch(/^\[mod:refresh-order-guard\] NOT CHECKED/)
  // nothing to check at all: no note
  expect(judge(`select record_refresh_step('${RUN}', 'keyword_plan', 'ready')`, false, undefined).kind).toBe('allow')
})

test('ASK: a board message carrying a heading list for a run', () => {
  expect(carriesHeadingList(HEADINGS)).toBe(true)
  const ask = `select public.ask_track('refresh-engine', 'page-fix', '${HEADINGS.replace(/'/g, "''")}', 'session_x', 'LC-1')`
  expect(judge(ask, false, ORDERS).kind).toBe('ask')
  const respond = `select respond(405, 'session_y', 'Headings for most-comfortable-velvet-sofas: Best Overall A, Best for Naps B, Best Budget C', null)`
  expect(judge(respond, false, ORDERS).kind).toBe('ask')
})

test('ALLOW: board messages without a heading list for a run', () => {
  // a request to fix the program, naming one heading in prose
  expect(judge(`select ask_track('seo', 'seo-review', 'Why did Best Overall drop from the keyword plan?', 's', 'LC-1')`, false, ORDERS).kind).toBe('allow')
  // headings but no run id or slug
  expect(carriesHeadingList('Best Overall A, Best Budget B, Best Splurge C')).toBe(false)
  // run id but only one heading
  expect(carriesHeadingList(`run ${RUN}: Best Overall is weak`)).toBe(false)
})

test('output detection: JSON key and jsonb_build_object, not the bare word', () => {
  expect(writesOutput(`'{"output": 1}'`)).toBe(true)
  expect(writesOutput(`jsonb_build_object('output', x)`)).toBe(true)
  expect(writesOutput(`p_note => 'no output yet'`)).toBe(false)
})

test('shadow runs through 2026-12-04 UTC, then enforces by itself', () => {
  expect(inShadow(Date.parse('2026-12-01T17:00:00Z'))).toBe(true)
  expect(inShadow(Date.parse('2026-12-04T23:59:59Z'))).toBe(true)
  expect(inShadow(Date.parse('2026-12-05T00:00:00Z'))).toBe(false)
})

// --- the mod in the engine

const SQLTOOL = 'mcp__Supabase__execute_sql'
const DENY_SQL = `select record_refresh_step('${RUN}', 'keyword_plan', 'done', 'hand', 'me')`

function world(on: any, opts: { now: string; clone?: boolean }) {
  const reached: string[] = []
  const toasts: string[] = []
  on('fs.read', (_$: any, e: any) => {
    if (opts.clone !== false && String(e.path) === '/home/claude/bbm-infrastructure/webflow/bulk-operations/refresh-spine/work_lists.json') return { value: LISTS } as any
    throw new Error(`ENOENT ${e.path}`)
  })
  on('env.get', () => ({ value: undefined }) as any)
  on('session.root', () => ({ value: '/home/claude' }) as any)
  on('clock.now', () => ({ value: Date.parse(opts.now) }) as any)
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', (_$: any, e: any) => { reached.push(e.tool); return { result: 'ok', text: 'ok' } as any })
  return { reached, toasts }
}

test('enforced: the order write is denied, prefixed and toasted, and never reaches Supabase', async ($: any, on: any) => {
  const w = world(on, { now: '2026-12-06T12:00:00Z' })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: DENY_SQL })
  expect(r.deny).toMatch(/^\[mod:refresh-order-guard\] /)
  expect(w.reached).toEqual([])
  expect(w.toasts.some(t => t.startsWith('[mod:refresh-order-guard] '))).toBe(true)
})

test('shadow: the write runs, with a would-deny note and a toast', async ($: any, on: any) => {
  const w = world(on, { now: '2026-12-02T12:00:00Z' })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: DENY_SQL })
  expect(r.deny).toBeUndefined()
  expect(w.reached).toEqual([SQLTOOL])
  expect(JSON.stringify(r.context)).toContain('SHADOW would-deny')
  expect(w.toasts.some(t => t.startsWith('[mod:refresh-order-guard] SHADOW'))).toBe(true)
})

test('enforced: a valid re-send passes silently (no prefix, no toast)', async ($: any, on: any) => {
  const w = world(on, { now: '2026-12-06T12:00:00Z' })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: DENY_SQL.replace("'done'", "'ready'") })
  expect(r.deny).toBeUndefined()
  expect(w.reached).toEqual([SQLTOOL])
  expect(w.toasts).toEqual([])
})

test('no clone: the write runs with a NOT CHECKED note', async ($: any, on: any) => {
  const w = world(on, { now: '2026-12-06T12:00:00Z', clone: false })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: DENY_SQL })
  expect(r.deny).toBeUndefined()
  expect(w.reached).toEqual([SQLTOOL])
  expect(JSON.stringify(r.context)).toContain('NOT CHECKED')
})

test('Bash without an rpc call is never judged', async ($: any, on: any) => {
  const w = world(on, { now: '2026-12-06T12:00:00Z' })
  const r: any = await $.tool.call({ tool: 'Bash', command: `grep -n "record_refresh_step('x', 'keyword_plan', 'done')" file.sql` })
  expect(r.deny).toBeUndefined()
  expect(w.reached).toEqual(['Bash'])
})

test('enforced: a heading list on the board is asked about and toasted (finding 3)', async ($: any, on: any) => {
  const ASK_SQL = `select respond(405, 's', 'most-comfortable-velvet-sofas: Best Overall A, Best for Naps B, Best Budget C', null)`
  const w = world(on, { now: '2026-12-06T12:00:00Z' })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: ASK_SQL }).catch((x: unknown) => ({ thrown: String(x) }))
  // The test engine grants every permission prompt, so the ask is pinned by askOut (what the PreToolUse handler
  // returns) and the engine run proves the handler fired: its toast, and no shadow note on the result.
  expect(askOut(judge(ASK_SQL, false, ORDERS), false)).toEqual({ ask: ASK_TEXT })
  expect(askOut(judge(ASK_SQL, false, ORDERS), true)).toBeUndefined()
  expect(askOut(judge(DENY_SQL, false, ORDERS), false)).toBeUndefined()
  expect(w.toasts).toEqual([ASK_TEXT.slice(0, 200)])
  expect(JSON.stringify(r)).not.toContain('SHADOW')
})

test('shadow: the same heading list runs, with a would-ask note', async ($: any, on: any) => {
  const ASK_SQL = `select respond(405, 's', 'most-comfortable-velvet-sofas: Best Overall A, Best for Naps B, Best Budget C', null)`
  const w = world(on, { now: '2026-12-02T12:00:00Z' })
  const r: any = await $.tool.call({ tool: SQLTOOL, project_id: 'p', query: ASK_SQL })
  expect(w.reached).toEqual([SQLTOOL])
  expect(JSON.stringify(r.context)).toContain('SHADOW would-ask')
})
