import { test, expect } from 'claude-code/testing'

import { blockText, jobOf, jobsOf, MAX_BLOCKS, signalOf, subscriptionOf, unwatched } from '../hooks/logic'

const T0 = Date.parse('2026-11-01T00:00:00Z')
const FN = 'https://tlcbwwgfqnasmiipgmmd.supabase.co/functions/v1/github-dispatch'

test('starts are recognised, each with its own key', () => {
  expect(jobOf({ tool: 'mcp__Supabase__execute_sql', query: `select net.http_post(url := '${FN}?secret=x', body := '{"workflow":"refresh-run.yml"}'::jsonb)` }, T0))
    .toMatchObject({ key: 'dispatch:refresh-run.yml' })
  expect(jobOf({ tool: 'mcp__Supabase__execute_sql', query: `select net.http_post(url := '${FN}', body := '{"action":"status","workflow":"refresh-run.yml"}'::jsonb)` }, T0)).toBeNull()
  expect(jobOf({ tool: 'mcp__Supabase__execute_sql', query: 'select 1' }, T0)).toBeNull()
  expect(jobOf({ tool: 'mcp__github__actions_run_trigger', method: 'run_workflow', owner: 'O', repo: 'r', workflow_id: '.github/workflows/DB-test.yml' }, T0))
    .toMatchObject({ key: 'run:o/r:db-test.yml' })
  expect(jobOf({ tool: 'mcp__github__actions_run_trigger', method: 'rerun_failed_jobs', owner: 'o', repo: 'r', run_id: 41 }, T0))
    .toMatchObject({ key: 'run:o/r:41' })
  expect(jobOf({ tool: 'mcp__github__actions_run_trigger', method: 'cancel_workflow_run', owner: 'o', repo: 'r', run_id: 41 }, T0)).toBeNull()
  expect(jobOf({ tool: 'mcp__GitHub_Custom__enable_pr_auto_merge', owner: 'o', repo: 'r', pullNumber: 2398 }, T0))
    .toMatchObject({ key: 'pr:o/r#2398' })
  const sh = jobsOf({ tool: 'Bash', command: 'cd x && gh workflow run db-test.yml -f a=1' }, T0)
  expect(sh.map(j => j.key)).toEqual(['bash:gh workflow run db-test.yml -f a=1'])
  // Every start in one command is recorded (CI reviewer, #2429 finding 2).
  expect(jobsOf({ tool: 'Bash', command: 'gh workflow run a.yml; gh workflow run b.yml' }, T0).map(j => j.key))
    .toEqual(['bash:gh workflow run a.yml', 'bash:gh workflow run b.yml'])
  expect(jobsOf({ tool: 'Bash', command: 'gh workflow run a.yml & gh workflow run b.yml' }, T0).map(j => j.key))
    .toEqual(['bash:gh workflow run a.yml', 'bash:gh workflow run b.yml'])
  expect(jobsOf({ tool: 'Bash', command: "bash -c 'gh workflow run c.yml'" }, T0).map(j => j.key)).toEqual(['bash:bash -c gh workflow run c.yml'])
  expect(jobsOf({ tool: 'Bash', command: 'gh pr merge 7 --auto --squash' }, T0)[0]?.key).toContain('gh pr merge')
  expect(jobsOf({ tool: 'Bash', command: 'gh run list; gh pr merge 7 --squash' }, T0)).toEqual([])
  // named in full, it is the PR's own job, so the PR's subscription covers it
  for (const c of ['gh pr merge 7 --auto --squash -R O/r', 'gh pr merge --auto --repo=O/r 7', 'gh pr merge --auto https://github.com/O/r/pull/7',
    'gh pr merge https://github.com/O/r/pull/7 --squash --auto', "gh pr merge 7 -R 'O/r' --auto && gh pr merge 7 --auto -R O/r"]) {
    expect(jobsOf({ tool: 'Bash', command: c }, T0).map(j => j.key)).toEqual(['pr:o/r#7'])
  }
  for (const c of ['gh pr merge my-branch --auto -R O/r', 'gh pr merge --auto -R O/r']) {
    expect(jobsOf({ tool: 'Bash', command: c }, T0)[0]?.key).toContain('bash:gh pr merge')
  }
  expect(jobsOf({ tool: 'mcp__github__enable_pr_auto_merge', owner: 'o', repo: 'r', pullNumber: 1 }, T0).map(j => j.key)).toEqual(['pr:o/r#1'])
  // A project thread has no GitHub connector: the same two starts through `gh api`.
  expect(jobsOf({ tool: 'Bash', command: 'gh api -X PUT repos/O/r/pulls/8/ccr/auto_merge -f merge_method=squash' }, T0).map(j => j.key)).toEqual(['pr:o/r#8'])
  expect(jobsOf({ tool: 'Bash', command: 'gh api repos/o/r/pulls/8/ccr/auto_merge' }, T0)).toEqual([])
  expect(jobsOf({ tool: 'Bash', command: 'gh api -X POST repos/o/r/actions/runs/41/rerun-failed-jobs' }, T0)[0]?.key).toContain('runs/41/rerun')
  expect(jobOf({ tool: 'Read', file_path: '/x' }, T0)).toBeNull()
})

const J = (key: string, extra = {}) => ({ key, what: key, startedAt: T0, ...extra })

test('a check-in covers any job, a subscription only its own pull request', () => {
  const jobs = [J('pr:o/r#1'), J('pr:o/r#2'), J('run:o/r:x.yml'), J('bash:gh workflow run y'), J('dispatch:a.yml', { checkIn: true })]
  expect(unwatched(jobs, ['pr:o/r#1']).map(j => j.key)).toEqual(['pr:o/r#2', 'run:o/r:x.yml', 'bash:gh workflow run y'])
  expect(unwatched(jobs, [])[0]!.key).toBe('pr:o/r#1')
})

test('subscriptions are read from the call, under the key the start uses', () => {
  const call = { owner: 'O', repo: 'r', pullNumber: 5 }
  expect(subscriptionOf({ tool: 'mcp__claude-code-remote__subscribe_pr_activity', ...call })).toEqual({ key: 'pr:o/r#5', on: true })
  expect(subscriptionOf({ tool: 'mcp__github__unsubscribe_pr_activity', ...call })).toEqual({ key: 'pr:o/r#5', on: false })
  for (const e of [{ tool: 'mcp__x__subscribe_pr_activity', owner: 'o', repo: 'r' }, { tool: 'mcp__x__get_pr', ...call }, {}]) {
    expect(subscriptionOf(e)).toBeNull()
  }
})

test('the block names each job, its fix and the release key', () => {
  const t = blockText([J('pr:o/r#3'), J('run:o/r:x.yml')])
  expect(t).toMatch(/^\[mod:unwatched-job-guard\] This session is about to end its turn waiting on 2 job/)
  const [, pr, run] = t.split('\n')
  expect(pr).toContain('subscribe_pr_activity')
  expect(pr).toContain('job "pr:o/r#3"')
  expect(run).toContain('send_later')
  expect(run).not.toContain('subscribe_pr_activity')
  expect(run).toContain('job "run:o/r:x.yml"')
})

test('the session signal reads child / top / unreadable', () => {
  const r = (ccr: unknown) => ({ content: [{ type: 'text', text: JSON.stringify({ ccr }) }] })
  expect(signalOf(r({ id: 's', parent_session_id: 'p' })).kind).toBe('child')
  // A project thread: its coordinator is the parent, so it is blocked like any child.
  expect(signalOf(r({ id: 's', parent_session_id: 'p', origin: 'claude-in-hearth' })).kind).toBe('child')
  expect(signalOf(r({ id: 's' })).kind).toBe('top')
  expect(signalOf({ isError: true }).kind).toBe('unreadable')
  expect(signalOf(r({})).kind).toBe('unreadable')
})

// ---- end to end ----

const CHILD = { content: [{ type: 'text', text: JSON.stringify({ ccr: { id: 's1', parent_session_id: 'p1' } }) }] }
const TOP = { content: [{ type: 'text', text: JSON.stringify({ ccr: { id: 's1' } }) }] }

function world(on: any, session: any) {
  const toasts: string[] = []
  on('clock.now', () => ({ value: T0 }) as any)
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('ui.log', () => ({ value: undefined }) as any)
  on('mcp.call', () => ({ value: session }) as any)
  on('tool.call', () => ({ result: { content: [{ type: 'text', text: 'ok' }] } }))
  on('classic.Stop', () => ({}))
  return toasts
}

const ARM = { tool: 'mcp__github__enable_pr_auto_merge', owner: 'o', repo: 'r', pullNumber: 5 }
const SUB = { tool: 'mcp__claude-code-remote__subscribe_pr_activity', owner: 'o', repo: 'r', pullNumber: 5 }
const stop = async ($: any) => String((await $.classic.Stop({ stop_hook_active: false })).block ?? '')

test('end to end: a child with an armed PR nobody watches is blocked, at most twice', async ($: any, on: any) => {
  world(on, CHILD)
  await $.tool.call(ARM)
  for (let i = 0; i < MAX_BLOCKS; i++) {
    const s: any = await $.classic.Stop({ stop_hook_active: i > 0 })
    expect(String(s.block ?? '')).toContain('o/r#5 armed for auto-merge')
  }
  const last: any = await $.classic.Stop({ stop_hook_active: true })
  expect(last.block).toBeUndefined()
})

test('end to end: a subscription holds its pull request, before or after the start, until it ends', async ($: any, on: any) => {
  world(on, CHILD)
  await $.tool.call(ARM)
  expect(await stop($)).toContain('subscribe_pr_activity')
  await $.tool.call(SUB)
  expect(await stop($)).toBe('')
  await $.tool.call({ ...SUB, tool: 'mcp__claude-code-remote__unsubscribe_pr_activity' })
  await $.tool.call(ARM)
  expect(await stop($)).toContain('o/r#5')
  await $.tool.call(SUB)
  await $.tool.call(ARM)
  expect(await stop($)).toBe('')
})

test('end to end: a shell start blocks until it is released', async ($: any, on: any) => {
  world(on, CHILD)
  await $.tool.call({ tool: 'Bash', command: 'gh workflow run db.yml' })
  expect(String((await $.classic.Stop({ stop_hook_active: false })).block ?? '')).toContain('bash:gh workflow run db.yml')
  const rel: any = await $.tool.call({ tool: 'mcp__unwatched-job-guard__release', job: 'bash:gh workflow run db.yml', reason: 'run 9 finished green' })
  // Two starts in one command: releasing one still leaves the other blocking.
  await $.tool.call({ tool: 'Bash', command: 'gh workflow run a.yml; gh workflow run b.yml' })
  await $.tool.call({ tool: 'mcp__unwatched-job-guard__release', job: 'bash:gh workflow run a.yml', reason: 'done' })
  expect(String((await $.classic.Stop({ stop_hook_active: false })).block ?? '')).toContain('bash:gh workflow run b.yml')
  await $.tool.call({ tool: 'mcp__unwatched-job-guard__release', job: 'bash:gh workflow run b.yml', reason: 'done' })
  expect(String(rel.result)).toContain('released')
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
})

test('end to end: a check-in holds open jobs', async ($: any, on: any) => {
  world(on, CHILD)
  await $.tool.call(ARM)
  expect(String((await $.classic.Stop({ stop_hook_active: false })).block ?? '')).toContain('o/r#5')
  await $.tool.call({ tool: 'mcp__claude-code-remote__send_later', delay_minutes: 30, message: 'check #5' })
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
})

test('end to end: a top-level session is never blocked, only toasted', async ($: any, on: any) => {
  const toasts = world(on, TOP)
  await $.tool.call(ARM)
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
  expect(toasts.join(' ')).toContain('nothing will wake you for')
})

test('end to end: a failed start is not recorded', async ($: any, on: any) => {
  on('tool.call', { tool: /enable_pr_auto_merge$/ }, () => ({ isError: true, result: 'auto-merge not allowed' }))
  world(on, CHILD)
  await $.tool.call(ARM)
  expect((await $.classic.Stop({ stop_hook_active: false })).block).toBeUndefined()
})
