import { test, expect, mock } from 'claude-code/testing'

// One met + one unmet case per obligation. The `on('tool.call')` beneath the
// plugin stands for the engine: it answers every call as a success, which is
// what the mod needs to count a write as having happened.
const setup = (on: any) => {
  mock.store(on)
  on('tool.call', () => ({ result: 'ok', text: 'ok' }) as any)
}
const call = ($: any, tool: string, input: Record<string, unknown> = {}) =>
  $.tool.call({ tool, ...input } as any)
const closeOut = async ($: any): Promise<string> =>
  JSON.stringify(await $.command.run({ command: 'close-out', args: '' } as any))
const MCP = (n: string) => `mcp__srv-1__${n}`
const ISSUE = (n: number, method = 'update') => ({ method, owner: 'brand-bridge-media', repo: 'bbm-work', issue_number: n })

// Two work signals make the session "non-trivial" for the INGEST obligation.
const doWork = async ($: any) => {
  await call($, MCP('merge_pull_request'), { owner: 'o', repo: 'r', pullNumber: 1 })
  await call($, MCP('merge_pull_request'), { owner: 'o', repo: 'r', pullNumber: 2 })
}

test('ingest unmet: non-trivial work, no knowledge_memories INSERT', async ($, on) => {
  setup(on)
  await doWork($)
  expect(await closeOut($)).toContain('Knowledge INGEST')
})

test('ingest met: knowledge_memories INSERT observed', async ($, on) => {
  setup(on)
  await doWork($)
  await call($, MCP('execute_sql'), { project_id: 'p', query: "INSERT INTO public.knowledge_memories (content) VALUES ('x')" })
  expect(await closeOut($)).not.toContain('Knowledge INGEST')
})

// LC-2118: the v2 Atlassian server settles the Jira obligation exactly as v1 does.
test('issue unmet: worked on, never commented', async ($, on) => {
  setup(on)
  await call($, MCP('issue_write'), ISSUE(3052))
  expect(await closeOut($)).toContain('no comment on WORK-3052')
})

test('issue met: a connector comment on the issue the session worked on', async ($, on) => {
  setup(on)
  await call($, MCP('issue_write'), ISSUE(3052))
  await call($, MCP('add_issue_comment'), { ...ISSUE(3052), body: 'done' })
  expect(await closeOut($)).toContain('nothing unmet')
})

test('issue met: commit and comment through the shell', async ($, on) => {
  setup(on)
  await call($, 'Bash', { command: 'git commit -m "HEALTH-42 Fix the alert"' })
  expect(await closeOut($)).toContain('no comment on HEALTH-42')
  await call($, 'Bash', { command: 'gh api repos/brand-bridge-media/bbm-health-issues/issues/42/comments -f body="Fixed; see PR"' })
  const out = await closeOut($)
  expect(out).not.toContain('no comment on HEALTH-42')
  expect(out).toContain('1 issue(s), 1 commented')
})

test('a publish asks for nothing: the refresh run does those steps itself', async ($, on) => {
  setup(on)
  await call($, MCP('data_cms_tool'), { actions: [{ publish_collection_items: { collection_id: 'c' } }] })
  const out = await closeOut($)
  expect(out).toContain('nothing unmet')
  expect(out).toContain('1 Webflow write(s)')
})

test('a failed write is not counted, and nothing is denied', async ($, on) => {
  mock.store(on)
  on('tool.call', () => ({ result: 'boom', text: 'boom', isError: true }) as any)
  await call($, MCP('execute_sql'), { project_id: 'p', query: "INSERT INTO public.knowledge_memories (content) VALUES ('x')" })
  await call($, MCP('merge_pull_request'), {})
  expect(await closeOut($)).toContain('nothing unmet')
})

// The nudge never blocks and never alters the answer: a wrap-up turn with
// unmet obligations shows a status line and still resolves to the model's text.
const turn = ($: any, answer: string) =>
  $.turn.complete({ answer, durationMs: 5, isAborted: false, turnId: 't1', reason: 'answer' } as any)

test('wrap-up turn with unmet obligations nudges and passes the answer through', async ($, on) => {
  setup(on)
  const lines: unknown[] = []
  on('ui.status', ((_$: any, e: any) => { lines.push(e.text); return { value: undefined } }) as any)
  on('ui.toast', (() => ({ value: undefined })) as any)
  on('turn.complete', ((_$: any, e: any) => ({ text: e.answer })) as any)
  await doWork($)
  const out: any = await turn($, 'All done, merged.')
  expect(out.text).toBe('All done, merged.')
  expect(JSON.stringify(lines)).toContain('close-out: 1 unmet')
})

test('mid-work turn stays quiet', async ($, on) => {
  setup(on)
  const lines: unknown[] = []
  on('ui.status', ((_$: any, e: any) => { lines.push(e.text); return { value: undefined } }) as any)
  on('turn.complete', ((_$: any, e: any) => ({ text: e.answer })) as any)
  await doWork($)
  await turn($, 'Reading the next file.')
  expect(JSON.stringify(lines)).not.toContain('close-out')
})

test('a list_published read is neither a write nor a publish', async ($, on) => {
  setup(on)
  await call($, MCP('data_cms_tool'), { actions: [{ list_published_items: { collection_id: 'c' } }] })
  expect(await closeOut($)).toContain('nothing unmet')
})

const sql = ($: any, query: string) => call($, MCP('execute_sql'), { project_id: 'p', query })

test('a phrase inside a quoted value is not an INSERT target', async ($, on) => {
  setup(on)
  await doWork($)
  await sql($, "select 1 from t where note = 'insert into knowledge_memories'")
  expect(await closeOut($)).toContain('Knowledge INGEST')
})

test('arguments nested under input are still detected', async ($, on) => {
  setup(on)
  await call($, MCP('issue_write'), { input: ISSUE(11) })
  expect(await closeOut($)).toContain('no comment on WORK-11')
})

test('unterminated, dollar-quoted and commented INSERT text does not meet INGEST', async ($, on) => {
  setup(on)
  await doWork($)
  await sql($, "select 1 from t where note = 'insert into knowledge_memories")
  await sql($, 'select $q$ insert into knowledge_memories $q$')
  await sql($, 'select 1 -- insert into knowledge_memories (content) values (1)')
  await sql($, 'select 1 /* insert into knowledge_memories */')
  expect(await closeOut($)).toContain('Knowledge INGEST')
})

test('a real INSERT after a comment and a literal still counts', async ($, on) => {
  setup(on)
  await doWork($)
  await sql($, "-- capture\nselect 'x'; INSERT INTO public.knowledge_memories (content) VALUES ('it''s done $$ ok')")
  expect(await closeOut($)).not.toContain('Knowledge INGEST')
})

test('an error-shaped result is not a confirmed write', async ($, on) => {
  mock.store(on)
  on('tool.call', () => ({ result: 'r', text: 'ERROR: permission denied' }) as any)
  await call($, MCP('issue_write'), ISSUE(12))
  expect(await closeOut($)).toContain('nothing unmet')
})

test('wrong-typed fields in a saved ledger are dropped on restore', async ($, on) => {
  mock.store(on, { 'session-close:ledger': { ingests: 'many', served: 'LC-1', runs: [], commits: true } })
  on('tool.call', () => ({ result: 'ok', text: 'ok' }) as any)
  on('command.register', (() => ({ value: undefined })) as any)
  on('session.start', (() => ({ cwd: '/tmp' })) as any)
  await $.session.start({ source: 'startup', cwd: '/tmp' } as any)
  await doWork($)
  expect(await closeOut($)).toContain('Knowledge INGEST')
})

test('ids that contain write words are not Webflow writes or publishes', async ($, on) => {
  setup(on)
  await call($, MCP('data_cms_tool'), { actions: [{ list_items: { collection_id: 'my_publish_test' } }] })
  await call($, MCP('data_cms_tool'), { actions: [{ list_items: { collection_id: 'create_me' } }] })
  await call($, MCP('data_cms_tool'), { actions: [{ get_item: { item_id: 'update_bulk_add_1' } }] })
  expect(await closeOut($)).toContain('nothing unmet')
})

test('only a result whose FIRST line reads as an error is discarded', async ($, on) => {
  mock.store(on)
  on('tool.call', () => ({ result: 'r', text: 'ERROR: permission denied' }) as any)
  await call($, MCP('issue_write'), ISSUE(13))
  expect(await closeOut($)).toContain('nothing unmet')
})

test('a later line that starts with "error" is ordinary output and still counts', async ($, on) => {
  mock.store(on)
  on('tool.call', () => ({ result: 'r', text: 'updated\nerror budget unchanged' }) as any)
  await call($, MCP('issue_write'), ISSUE(14))
  expect(await closeOut($)).toContain('no comment on WORK-14')
})

test('an observer that throws never changes the tool result', async ($, on) => {
  // The store write inside observing blows up; the tool's own answer must
  // still come back exactly as the engine gave it.
  on('store.set', (() => { throw new Error('boom') }) as any)
  on('tool.call', () => ({ result: 'untouched', text: 'untouched' }) as any)
  const out: any = await call($, MCP('issue_write'), ISSUE(15))
  expect(out.result).toBe('untouched')
  expect(out.text).toBe('untouched')
})

const startSession = async ($: any, on: any, savedId: string, currentId: string) => {
  mock.store(on, { 'session-close:ledger': { served: ['LC-76', 'WORK-77'], sessionId: savedId } })
  on('session.id', (() => ({ value: currentId })) as any)
  on('command.register', (() => ({ value: undefined })) as any)
  on('session.start', (() => ({ cwd: '/tmp' })) as any)
  await $.session.start({ source: 'startup', cwd: '/tmp' } as any)
}

test('a ledger saved by another session is not inherited', async ($, on) => {
  await startSession($, on, 'session_old', 'session_new')
  expect(await closeOut($)).toContain('nothing unmet')
})

test('the same session restores its own ledger', async ($, on) => {
  await startSession($, on, 'session_same', 'session_same')
  const out = await closeOut($)
  expect(out).toContain('no comment on WORK-77')
  expect(out).not.toContain('LC-76')
})
