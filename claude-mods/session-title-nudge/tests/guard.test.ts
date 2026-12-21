import { test, expect } from 'claude-code/testing'

// The Python check is tested by its own --selftest (claude-mods.yml runs it). These tests pin
// the mod's plumbing: which calls reach the check, what it is sent, how its verdict maps.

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
  on('tool.call', (_$: any, e: any) => { reached.push(e); return { result: 'ok', text: '{\"key\":\"LCH-9\"}' } as any })
  return { runs, toasts, reached }
}

const note = (event: string, text: string) =>
  JSON.stringify({ hookSpecificOutput: { hookEventName: event, additionalContext: text } })

test('session start carries the naming convention', async ($: any, on: any) => {
  const w = world(on, { stdout: note('SessionStart', '[mod:session-title-nudge] Name this session') })
  on('classic.SessionStart', () => ({}))
  const r: any = await $.classic.SessionStart({ source: 'startup' })
  expect(r.additionalContext).toEqual(['[mod:session-title-nudge] Name this session'])
  expect(JSON.parse(w.runs[0]!.stdin)).toEqual({ hook_event_name: 'SessionStart' })
})

const CREATE = { tool: 'mcp__GitHub_Custom__issue_write', method: 'create', owner: 'brand-bridge-media', repo: 'bbm-health-issues', title: 't' }

test('a new infrastructure issue gets the rename reminder, read from the create result', async ($: any, on: any) => {
  const w = world(on, { stdout: note('PostToolUse', '[mod:session-title-nudge] HEALTH-9 now exists') })
  const r: any = await $.tool.call(CREATE as any)
  expect(r.context).toEqual(['[mod:session-title-nudge] HEALTH-9 now exists'])
  const sent = JSON.parse(w.runs[0]!.stdin)
  expect(sent.tool_name).toBe('mcp__GitHub_Custom__issue_write')
  expect(sent.tool_input).toEqual({ method: 'create', owner: 'brand-bridge-media', repo: 'bbm-health-issues', title: 't' })
  expect(sent.tool_response).toBe('{"key":"LCH-9"}')
})

test('a shell command that does not name bbm-health-issues never starts the check', async ($: any, on: any) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'ls -la' } as any)
  expect(w.runs.length).toBe(0)
  await $.tool.call({ tool: 'Bash', command: 'gh api repos/brand-bridge-media/bbm-health-issues/issues -f title=x' } as any)
  expect(w.runs.length).toBe(1)
})

test('#2911: a bbm-work issue create in the shell reaches the check', async ($: any, on: any) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'gh api repos/brand-bridge-media/bbm-work/issues -f title=x' } as any)
  expect(w.runs.length).toBe(1)
  await $.tool.call({ tool: 'Bash', command: 'gh api repos/brand-bridge-media/bbm-content/issues -f title=x' } as any)
  expect(w.runs.length).toBe(1)
})

test('LC-2141: a Jira create no longer reaches the check', async ($: any, on: any) => {
  const w = world(on)
  await $.tool.call({ tool: 'mcp__Atlassian__createJiraIssue', cloudId: 'c', projectKey: 'LCH' } as any)
  expect(w.runs.length).toBe(0)
})

test('a failed check adds nothing', async ($: any, on: any) => {
  world(on, { throws: true })
  const r: any = await $.tool.call(CREATE as any)
  expect(r.context).toBeUndefined()
})
