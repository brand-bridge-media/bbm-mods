import { test, expect } from 'claude-code/testing'

// The rule itself (missing panel, wrong PR, missing row, old version, stop and watch, unreadable) is tested by the
// Python check's own --selftest, which CI runs. These tests pin the plumbing: which calls reach the check, that the
// thread is read before a verdict, that a shadow note never stops the call, a deny does, and every failure lets it through.

const NOTE = JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', additionalContext: '[mod:t2-panel-guard] SHADOW no panel' } })
const DENY = JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'deny', permissionDecisionReason: '[mod:t2-panel-guard] no panel' } })
const NEED = JSON.stringify({ need_thread: true, since: 1000 })
const CARD = { tool: 'mcp__hearthbot__request_decision', question: 'Approve PR #7: raise the cap?', options: [] }
const SIGN = { tool: 'Bash', command: "gh api repos/o/r/actions/workflows/t2-claude-review.yml/dispatches -f 'inputs[action]=yes'" }

function world(on: any, answers: { exitCode?: number; stdout?: string; throws?: boolean }[], pages: (string | null)[] = []) {
  const runs: any[] = []
  const reads: any[] = []
  const toasts: string[] = []
  const reached: any[] = []
  on('process.run', (_$: any, e: any) => {
    const a = answers[Math.min(runs.length, answers.length - 1)]!
    runs.push(JSON.parse(String(e.init?.stdin ?? '{}')))
    if (a.throws) throw new Error('spawn failed')
    return { value: { exitCode: a.exitCode ?? 0, stdout: a.stdout ?? '', stderr: '' } } as any
  })
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('mcp.call', (_$: any, e: any) => {
    const page = pages[reads.length]
    reads.push(e)
    if (page === null || page === undefined) throw new Error('no server')
    return { value: { content: [{ type: 'text', text: page }] } } as any
  })
  on('tool.call', (_$: any, e: any) => { reached.push(e); return { result: 'ok', text: 'ok' } as any })
  return { runs, reads, toasts, reached }
}

const page = (at: string, more: boolean) => JSON.stringify({ messages: [{ created_at: at }], cursor: 'c1', has_more: more })

test('shadow: the card still posts and the check saw its question', async ($: any, on: any) => {
  const w = world(on, [{ stdout: NOTE }])
  const r: any = await $.tool.call(CARD)
  expect(r.deny).toBeUndefined()
  expect(w.reached.length).toBe(1)
  expect(w.runs[0].tool_name).toBe(CARD.tool)
  expect(w.runs[0].tool_input.question).toBe(CARD.question)
  expect(w.toasts[0]).toContain('[mod:t2-panel-guard]')
})

for (const call of [CARD, SIGN, { tool: 'mcp__github__actions_run_trigger', workflow_id: 't2-claude-review.yml', inputs: { action: 'yes' } }]) {
  test(`enforce: a deny stops ${call.tool}`, async ($: any, on: any) => {
    const w = world(on, [{ stdout: DENY }])
    const r: any = await $.tool.call(call)
    expect(String(r.deny ?? r.text)).toContain('[mod:t2-panel-guard] no panel')
    expect(w.reached.length).toBe(0)
  })
}

for (const call of [{ tool: 'Bash', command: 'ls -la' }, { tool: 'mcp__hearthbot__request_decision', question: 'Which cap?' },
  { tool: 'mcp__hearthbot__post_message', text: 'Approve PR #7?' }]) {
  test(`never starts the check: ${JSON.stringify(call)}`, async ($: any, on: any) => {
    const w = world(on, [{ stdout: DENY }])
    await $.tool.call(call)
    expect(w.runs.length).toBe(0)
    expect(w.reached.length).toBe(1)
  })
}

test('the thread is read, page by page, before the verdict', async ($: any, on: any) => {
  const w = world(on, [{ stdout: NEED }, { stdout: DENY }], [page('2026-12-28T12:00:00Z', true), page('2026-12-28T11:00:00Z', false)])
  await $.tool.call(CARD)
  expect(w.reads.length).toBe(2)
  expect(w.runs.length).toBe(2)
  expect(w.runs[0].thread).toBeUndefined()
  expect(w.runs[1].thread.pages.length).toBe(2)
  expect(w.runs[1].thread.more).toBe(false)
  expect(w.reached.length).toBe(0)
})

test('reading stops once it is past the commit', async ($: any, on: any) => {
  const w = world(on, [{ stdout: NEED }, { stdout: '' }], [page('1970-01-01T00:00:01Z', true), page('1970-01-01T00:00:00Z', true)])
  await $.tool.call(CARD)
  expect(w.reads.length).toBe(1)
  expect(w.runs[1].thread.more).toBe(true)
})

test('an unreadable thread is handed over as null, never as "no panel"', async ($: any, on: any) => {
  const w = world(on, [{ stdout: NEED }, { stdout: NOTE }], [null])
  await $.tool.call(CARD)
  expect(w.runs[1].thread).toBe(null)
  expect(w.reached.length).toBe(1)
})

for (const [label, answer] of [['silence', { stdout: '' }], ['a non-zero exit', { exitCode: 1, stdout: DENY }],
  ['junk output', { stdout: 'not json' }], ['a spawn failure', { throws: true }]] as const) {
  test(`${label} from the check lets the call through`, async ($: any, on: any) => {
    const w = world(on, [answer as any])
    const r: any = await $.tool.call(SIGN)
    expect(r.deny).toBeUndefined()
    expect(w.reached.length).toBe(1)
  })
}
