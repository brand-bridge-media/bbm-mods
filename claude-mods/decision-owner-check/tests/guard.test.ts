import { test, expect } from 'claude-code/testing'

// The rule itself (bad case, valid cases, modes) is tested by the Python check's own --selftest, which
// claude-mods.yml runs. These tests pin the plumbing: which calls reach the check, that a shadow note
// never stops the reply, that an enforce deny does, and that every failure lets the reply through.

export function world(on: any, answer: { exitCode?: number; stdout?: string; throws?: boolean } = {}) {
  const runs: { argv: string[]; stdin: string }[] = []
  const toasts: string[] = []
  const reached: any[] = []
  on('process.run', (_$: any, e: any) => {
    runs.push({ argv: [...e.argv], stdin: String(e.init?.stdin ?? '') })
    if (answer.throws) throw new Error('spawn failed')
    return { value: { exitCode: answer.exitCode ?? 0, stdout: answer.stdout ?? '', stderr: '' } } as any
  })
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', (_$: any, e: any) => { reached.push(e); return { result: 'ok', text: 'ok' } as any })
  return { runs, toasts, reached }
}

const NOTE = JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', additionalContext: '[mod:decision-owner-check] SHADOW relayed' } })
const DENY = JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: '[mod:decision-owner-check] relayed' } })
const POST = { tool: 'mcp__hearthbot__post_message', text: 'NEEDS YOU: Catalog & Prices needs your yes.' }

test('shadow: the reply still posts and the check saw its text', async ($: any, on: any) => {
  const w = world(on, { stdout: NOTE })
  const r: any = await $.tool.call(POST)
  expect(r.deny).toBeUndefined()
  expect(w.reached.length).toBe(1)
  expect(w.runs[0]!.argv.slice(0, 2)).toEqual(['python3', '-I'])
  expect(w.runs[0]!.argv[2]).toMatch(/hooks\/decision-owner-check\.py$/)
  const sent = JSON.parse(w.runs[0]!.stdin)
  expect(sent.tool_name).toBe('mcp__hearthbot__post_message')
  expect(sent.tool_input.text).toBe(POST.text)
})

test('enforce: a deny stops the reply and is toasted', async ($: any, on: any) => {
  const w = world(on, { stdout: DENY })
  const r: any = await $.tool.call(POST)
  expect(String(r.deny ?? r.text)).toContain('[mod:decision-owner-check] relayed')
  expect(w.reached.length).toBe(0)
  expect(w.toasts[0]).toContain('[mod:decision-owner-check]')
})

for (const tool of ['mcp__hearthbot__edit_message', 'mcp__hearthbot__request_decision']) {
  test(`${tool} reaches the check`, async ($: any, on: any) => {
    const w = world(on, { stdout: '' })
    await $.tool.call({ tool, text: 'x' })
    expect(w.runs.length).toBe(1)
    expect(w.reached.length).toBe(1)
  })
}

for (const tool of ['Bash', 'mcp__hearthbot__react', 'mcp__hearthbot__update_progress_checklist']) {
  test(`${tool} never starts the check`, async ($: any, on: any) => {
    const w = world(on, { stdout: DENY })
    await $.tool.call({ tool, text: 'NEEDS YOU: Catalog & Prices needs your yes.' })
    expect(w.runs.length).toBe(0)
    expect(w.reached.length).toBe(1)
  })
}

for (const [label, answer] of [['silence', { stdout: '' }], ['a non-zero exit', { exitCode: 1, stdout: DENY }],
  ['junk output', { stdout: 'not json' }], ['a spawn failure', { throws: true }]] as const) {
  test(`${label} from the check lets the reply through`, async ($: any, on: any) => {
    const w = world(on, answer as any)
    const r: any = await $.tool.call(POST)
    expect(r.deny).toBeUndefined()
    expect(w.reached.length).toBe(1)
  })
}

test('Stop in shadow: toast only, the turn ends', async ($: any, on: any) => {
  const w = world(on, { stdout: JSON.stringify({ systemMessage: '[mod:decision-owner-check] SHADOW relayed' }) })
  on('classic.Stop', () => ({}))
  const r: any = await $.classic.Stop({ stop_hook_active: false, transcript_path: '/t.jsonl' })
  expect(r.block).toBeUndefined()
  expect(w.toasts[0]).toContain('[mod:decision-owner-check]')
  expect(JSON.parse(w.runs[0]!.stdin).transcript_path).toBe('/t.jsonl')
})

test('Stop in enforce: a block blocks the turn end', async ($: any, on: any) => {
  world(on, { stdout: JSON.stringify({ decision: 'block', reason: '[mod:decision-owner-check] relayed' }) })
  on('classic.Stop', () => ({}))
  const r: any = await $.classic.Stop({ stop_hook_active: false })
  expect(r.block).toBe('[mod:decision-owner-check] relayed')
})
