import { test, expect } from 'claude-code/testing'

// Decisions are tested by the Python check's own --selftest (claude-mods.yml runs it). These tests pin the plumbing:
// what the check is sent, when it is not asked at all, how its verdict maps, and that every failure fails open.

const T0 = Date.parse('2026-12-25T20:00:00Z')
const SEND = 'mcp__claude-code-remote__send_later'
const SESSION = '{"ccr":{"id":"session_01ME", "origin":"claude-in-hearth"}}'
const page = (extra = '') => `{"data":[{"persistent_session_id":"session_01ME"}], "has_more":${extra ? 'true' : 'false'}${extra}}`
const text = (t: string) => ({ content: [{ type: 'text', text: t }, { type: 'text', text: 'note: more' }] })
const answer = (v: object) => ({ exitCode: 0, stdout: JSON.stringify({ verdict: 'MISS', reason: 'r', key: '', block: null, advice: null, ...v }), stderr: '' })

function world(on: any, o: { out?: any; throws?: boolean; refused?: boolean; replies?: Record<string, any> } = {}) {
  const runs: any[] = []
  const asked: any[] = []
  const replies: Record<string, any> = { get_session: text(SESSION), list_threads: text('{"sessions":[]}'), list_triggers: text(page()), ...o.replies }
  on('clock.now', () => ({ value: T0 }) as any)
  on('ui.log', () => ({ value: undefined }) as any)
  on('mcp.call', (_$: any, e: any) => {
    asked.push({ server: e.server, tool: e.tool, args: e.args })
    const r = replies[e.tool]
    return { value: typeof r === 'function' ? r(e.args) : r } as any
  })
  on('process.run', (_$: any, e: any) => {
    runs.push({ argv: [...e.argv], payload: JSON.parse(String(e.init?.stdin ?? '{}')) })
    if (o.throws) throw new Error('spawn failed')
    return { value: o.out ?? answer({}) } as any
  })
  on('classic.Stop', () => ({}))
  on('tool.call', () => (o.refused ? { isError: true, result: 'no' } : { result: 'ok', text: 'ok' }) as any)
  return { runs, asked }
}
const stop = ($: any) => $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
const post = ($: any, tool = SEND) => $.tool.call({ tool, delay_minutes: 1260, message: 'm' })

test('Stop sends the check the server state and a block ends in a block', async ($: any, on: any) => {
  const w = world(on, { out: answer({ key: 'k1', block: '[mod:thread-reminder-guard] set it' }) })
  expect((await stop($)).block).toBe('[mod:thread-reminder-guard] set it')
  expect(w.runs[0].argv.slice(0, 2)).toEqual(['python3', '-I'])
  expect(w.runs[0].argv[2]).toMatch(/hooks\/thread-reminder-guard\.py$/)
  const p = w.runs[0].payload
  expect([p.event, p.now_ms, p.triggers_more, p.transcript_path]).toEqual(['stop', T0, false, '/t.jsonl'])
  expect(p.session).toContain('session_01ME')
  expect(p.threads).toContain('sessions')
  expect(p.triggers.length).toBe(1)
  expect(p.seen).toEqual([])
  await stop($)
  expect(w.runs[1].payload.seen).toEqual(['k1']) // the second turn end knows this wake-up was already judged
})

test('shadow (no block text): the turn ends', async ($: any, on: any) => {
  world(on, { out: answer({ key: 'k1' }) })
  expect((await stop($)).block).toBeUndefined()
})

test('a silent turn end is refused at the call, once, and never reaches Stop unjudged', async ($: any, on: any) => {
  const w = world(on, { out: answer({ key: 'k1', block: '[mod:thread-reminder-guard] set it' }) })
  const r: any = await $.tool.call({ tool: 'mcp__hearthbot__no_reply_needed' })
  expect(String(r.deny ?? r.text)).toContain('[mod:thread-reminder-guard] set it')
  expect(w.runs[0].payload.event).toBe('stop')
  await stop($)
  expect(w.runs[1].payload.seen).toEqual(['k1'])
})

test('shadow: a silent turn end goes through', async ($: any, on: any) => {
  world(on, { out: answer({ key: 'k1' }) })
  const r: any = await $.tool.call({ tool: 'mcp__hearthbot__no_reply_needed' })
  expect(r.deny).toBeUndefined()
  expect(r.text).toBe('ok')
})

test('no scheduled task names this session: the check is not even started', async ($: any, on: any) => {
  const w = world(on, { replies: { list_triggers: text('{"data":[{"persistent_session_id":"session_01OTHER"}], "has_more":false}') } })
  expect((await stop($)).block).toBeUndefined()
  expect(w.runs.length).toBe(0)
  expect(w.asked.some(a => a.tool === 'list_threads')).toBe(false)
})

test('pages are followed to the end, an empty page included', async ($: any, on: any) => {
  const w = world(on, { replies: { list_triggers: (a: any) => a.cursor ? text(page()) : text('{"data":[], "has_more":true, "next_cursor":"c2"}') } })
  await stop($)
  expect(w.runs[0].payload.triggers.length).toBe(2)
  expect(w.runs[0].payload.triggers_more).toBe(false)
  const calls = w.asked.filter(a => a.tool === 'list_triggers')
  expect(calls.map(a => a.args.cursor)).toEqual([undefined, 'c2'])
  expect(calls[0].args.enabled).toBe(true)
})

test('more pages than it reads is said, not hidden', async ($: any, on: any) => {
  const w = world(on, { replies: { list_triggers: text(page(', "next_cursor":"c"')) } })
  await stop($)
  expect(w.runs[0].payload.triggers.length).toBe(5)
  expect(w.runs[0].payload.triggers_more).toBe(true)
})

test('more pages with no way to reach them is said, not hidden', async ($: any, on: any) => {
  const w = world(on, { replies: { list_triggers: text(page(', "note":"no cursor"')) } })
  await stop($)
  expect(w.runs[0].payload.triggers.length).toBe(1)
  expect(w.runs[0].payload.triggers_more).toBe(true)
})

test('an unreadable source reaches the check as null', async ($: any, on: any) => {
  const no = { isError: true, content: [{ type: 'text', text: 'no' }] }
  const w = world(on, { replies: { get_session: no, list_threads: no, list_triggers: no } })
  await stop($)
  const p = w.runs[0].payload
  expect([p.session, p.threads, p.triggers]).toEqual([null, null, null])
})

test('scheduling a wake-up gets the advice beside its result', async ($: any, on: any) => {
  const w = world(on, { out: answer({ advice: '[mod:thread-reminder-guard] set days: 1' }) })
  const r: any = await post($)
  expect(r.context).toEqual(['[mod:thread-reminder-guard] set days: 1'])
  expect(w.runs[0].payload.event).toBe('advise')
})

test('a scheduling call that failed gets no advice', async ($: any, on: any) => {
  const w = world(on, { refused: true, out: answer({ advice: 'x' }) })
  expect(((await post($)) as any).context).toBeUndefined()
  expect(w.runs.length).toBe(0)
})

test('no advice, no note; other tools never start the check', async ($: any, on: any) => {
  const w = world(on)
  expect(((await post($)) as any).context).toBeUndefined()
  await post($, 'Bash')
  expect(w.runs.length).toBe(1)
})

for (const [label, o] of [['a spawn failure', { throws: true }], ['a non-zero exit', { out: { exitCode: 1, stdout: '{"block":"x"}' } }],
  ['junk output', { out: { exitCode: 0, stdout: 'not json' } }], ['an answer with no verdict', { out: { exitCode: 0, stdout: '{"block":"x"}' } }]] as const) {
  test(`${label} lets the turn end and the call through`, async ($: any, on: any) => {
    world(on, o as any)
    expect((await stop($)).block).toBeUndefined()
    expect(((await post($)) as any).context).toBeUndefined()
  })
}
