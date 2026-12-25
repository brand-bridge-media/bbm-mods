import { test, expect } from 'claude-code/testing'

// Decisions are tested by the Python check's own --selftest (claude-mods.yml runs it). These tests pin
// the plumbing: what the check is sent, how its verdict maps to a block, and that every failure fails open.

const T0 = Date.parse('2026-12-25T22:00:00Z')
const SESSION = JSON.stringify({ ccr: { id: 's1' } })
const answer = (v: object) => ({ exitCode: 0, stdout: JSON.stringify({ block: null, ...v }), stderr: '' })
const BLOCKING = answer({ verdict: 'BLOCK', reason: '1 open', block: '[mod:idle-backstop-guard] name the next owner\nsecond line' })
const NEEDS = (...needs: string[]) => answer({ verdict: 'NOT CHECKED', reason: 'live state not read yet', needs })
const PASSING = answer({ verdict: 'PASS', reason: 'no open pull request' })

// `out` answers every question to the check, `outs` one by one; `gh` maps an API path to what the command prints.
function world(on: any, o: { out?: any; outs?: any[]; throws?: boolean; session?: any; gh?: Record<string, any> } = {}) {
  const runs: { argv: string[]; payload: any }[] = []
  const gh: string[][] = []
  const sessions: string[] = []
  const toasts: string[] = []
  const logs: string[] = []
  on('clock.now', () => ({ value: T0 }) as any)
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('ui.log', (_$: any, e: any) => { logs.push(e.text ?? e.message ?? JSON.stringify(e)); return { value: undefined } as any })
  on('mcp.call', (_$: any, e: any) => { sessions.push(e.tool); return { value: o.session ?? { content: [{ type: 'text', text: SESSION }] } } as any })
  on('process.run', (_$: any, e: any) => {
    if (e.argv[0] === 'gh') {
      gh.push([...e.argv])
      const r = o.gh?.[e.argv[2]]
      if (r === undefined) throw new Error('no gh')
      return { value: typeof r === 'string' ? { exitCode: 0, stdout: r, stderr: '' } : r } as any
    }
    runs.push({ argv: [...e.argv], payload: JSON.parse(String(e.init?.stdin ?? '{}')) })
    if (o.throws) throw new Error('spawn failed')
    return { value: o.outs?.[runs.length - 1] ?? o.out ?? BLOCKING } as any
  })
  on('classic.Stop', () => ({}))
  return { runs, toasts, logs, gh, sessions }
}

test('Stop sends the transcript and the refusal count, and a BLOCK ends in a block with the check\'s text', async ($: any, on: any) => {
  const w = world(on)
  const s: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/tmp/t.jsonl' })
  expect(s.block).toBe('[mod:idle-backstop-guard] name the next owner\nsecond line')
  expect(w.runs[0]!.argv.slice(0, 2)).toEqual(['python3', '-I'])
  expect(w.runs[0]!.argv[2]).toMatch(/hooks\/idle-backstop-guard\.py$/)
  expect(w.runs[0]!.payload).toEqual({ transcript_path: '/tmp/t.jsonl', blocks: 0 })
  expect(w.toasts).toEqual(['[mod:idle-backstop-guard] name the next owner']) // first line only
  expect(w.logs.join(' ')).toContain('receipt: BLOCK')
})

test('a turn end the check settles costs no GitHub and no session read', async ($: any, on: any) => {
  const w = world(on, { out: PASSING })
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  expect([w.runs.length, w.gh.length, w.sessions.length]).toEqual([1, 0, 0])
  expect(w.toasts).toEqual([])
  expect(w.runs[0]!.payload.transcript_path).toBeNull()
})

test('before a refusal the live state of each PR is read, and the second answer stands', async ($: any, on: any) => {
  const w = world(on, {
    outs: [NEEDS('pr:o/r#1', 'pr:o/r#2', 'pr:o/r#3', 'pr:o/r#4', 'pr:odd'), BLOCKING],
    gh: { 'repos/o/r/pulls/1': 'open\n', 'repos/o/r/pulls/2': 'closed\n', 'repos/o/r/pulls/3': { exitCode: 1, stdout: 'open', stderr: 'HTTP 404' } },
  })
  const s: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/tmp/t.jsonl' })
  expect(s.block).toContain('name the next owner')
  expect(w.gh[0]).toEqual(['gh', 'api', 'repos/o/r/pulls/1', '--jq', '.state'])
  expect(w.gh.length).toBe(4) // a key that is not a PR is never sent to gh
  expect(w.runs[1]!.payload).toEqual({ transcript_path: '/tmp/t.jsonl', blocks: 0, session: SESSION,
    pr_states: { 'pr:o/r#1': 'open', 'pr:o/r#2': 'closed', 'pr:o/r#3': null, 'pr:o/r#4': null, 'pr:odd': null } })
})

test('an answer that is neither open nor closed is unread', async ($: any, on: any) => {
  const w = world(on, { outs: [NEEDS('pr:o/r#1'), PASSING], gh: { 'repos/o/r/pulls/1': '{"message":"open"}' } })
  await $.classic.Stop({ stop_hook_active: false })
  expect(w.runs[1]!.payload.pr_states).toEqual({ 'pr:o/r#1': null })
})

test('at most ten PRs are read', async ($: any, on: any) => {
  const w = world(on, { outs: [NEEDS(...Array.from({ length: 12 }, (_, i) => `pr:o/r#${i + 1}`)), PASSING] })
  await $.classic.Stop({ stop_hook_active: false })
  expect(w.gh.length).toBe(10)
})

test('an unreadable session is sent as null', async ($: any, on: any) => {
  const w = world(on, { outs: [NEEDS('pr:o/r#1'), PASSING], session: { isError: true, content: [{ type: 'text', text: 'no' }] } })
  await $.classic.Stop({ stop_hook_active: false })
  expect(w.runs[1]!.payload.session).toBeNull()
})

test('a second question that is not answered lets the turn end', async ($: any, on: any) => {
  const w = world(on, { outs: [NEEDS('pr:o/r#1'), { exitCode: 1, stdout: '', stderr: 'x' }] })
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  expect(w.toasts[0]).toContain('NOT CHECKED: the check did not answer')
})

test('a NOT CHECKED verdict lets the turn end with a toast; OFF is silent', async ($: any, on: any) => {
  const o: any = { out: answer({ verdict: 'NOT CHECKED', reason: 'no transcript' }) }
  const w = world(on, o)
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  o.out = answer({ verdict: 'OFF', reason: 'owner rule off' })
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  expect(w.toasts).toEqual(['[mod:idle-backstop-guard] NOT CHECKED: no transcript'])
})

test('shadow mode: a would-block is toasted, and the turn still ends', async ($: any, on: any) => {
  const w = world(on, { out: answer({ verdict: 'NOT CHECKED', reason: '1 open; shadow mode', shadow: '[mod:idle-backstop-guard] SHADOW owner rule would block: 1 open' }) })
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  expect(w.toasts).toEqual(['[mod:idle-backstop-guard] SHADOW owner rule would block: 1 open'])
})

for (const [label, o] of [
  ['a spawn failure', { throws: true }],
  ['a non-zero exit', { out: { ...BLOCKING, exitCode: 1 } }],
  ['junk output', { out: { exitCode: 0, stdout: 'not json' } }],
  ['silence', { out: { exitCode: 0, stdout: '' } }],
  ['an unknown verdict string', { out: { exitCode: 0, stdout: JSON.stringify({ verdict: 'pass', reason: 'x', block: null }) } }],
  ['a BLOCK with no text', { out: { exitCode: 0, stdout: JSON.stringify({ verdict: 'BLOCK', reason: 'x', block: null }) } }],
  ['a BLOCK with empty text', { out: { exitCode: 0, stdout: JSON.stringify({ verdict: 'BLOCK', reason: 'x', block: '' }) } }],
] as const) {
  test(`${label} from the check fails open with a NOT CHECKED toast`, async ($: any, on: any) => {
    const w = world(on, o as any)
    expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
    expect(w.toasts[0]).toContain('NOT CHECKED')
  })
}

test('a malformed BLOCK does not count as a refusal', async ($: any, on: any) => {
  const w = world(on, { out: { exitCode: 0, stdout: JSON.stringify({ verdict: 'BLOCK', reason: 'x', block: null }) } })
  for (let i = 0; i < 4; i++) await $.classic.Stop({ stop_hook_active: i > 0 })
  expect(w.runs.map(r => r.payload.blocks)).toEqual([0, 0, 0, 0])
})

test('the refusal count rises on BLOCK and is sent to the check; PASS resets it', async ($: any, on: any) => {
  const w = world(on)
  await $.classic.Stop({ stop_hook_active: false })
  await $.classic.Stop({ stop_hook_active: true })
  expect(w.runs.map(r => r.payload.blocks)).toEqual([0, 1])
})

test('a released turn re-arms the guard: the count returns to zero', async ($: any, on: any) => {
  const o: any = {}
  const w = world(on, o)
  await $.classic.Stop({ stop_hook_active: false }) // BLOCK -> count 1
  await $.classic.Stop({ stop_hook_active: true }) // BLOCK -> count 2
  o.out = { exitCode: 0, stdout: JSON.stringify({ verdict: 'NOT CHECKED', reason: 'released after 3 refusals', block: null, released: true }) }
  await $.classic.Stop({ stop_hook_active: true }) // released -> count 0
  o.out = undefined
  await $.classic.Stop({ stop_hook_active: false })
  expect(w.runs.map(r => r.payload.blocks)).toEqual([0, 1, 2, 0])
})
