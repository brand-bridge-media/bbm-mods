import { test, expect } from 'claude-code/testing'

import { ghCalls, inShadow, judge, readsOf, SHADOW_UNTIL } from '../hooks/logic'

const G = 'mcp__GitHub_Custom__'
const O = 'brand-bridge-media'
const AFTER = '2027-01-10T12:00:00Z'   // enforced
const DURING = '2026-12-21T12:00:00Z'  // shadow

function world(on: any, now: string) {
  const toasts: string[] = []
  const reached: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('clock.now', () => ({ value: Date.parse(now) }) as any)
  on('tool.call', (_$: any, e: any) => { reached.push(e.tool); return { result: 'ok', text: 'ok' } as any })
  return { toasts, reached }
}
const denied = (r: any) => String(r?.deny ?? '')
const comment = (repo: string, n: number) => ({ tool: `${G}add_issue_comment`, owner: O, repo, issue_number: n, body: 'x' })
const getComments = (repo: string, n: number) => ({ tool: `${G}issue_read`, method: 'get_comments', owner: O, repo, issue_number: n })

test('logic: a tracker comment with no read is denied, naming both ways to read first', () => {
  const v = judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 261 }, [])
  expect(v.kind).toBe('deny')
  const t = (v as any).text
  expect(t.startsWith('[mod:issue-read-before-write] REFUSED')).toBe(true)
  expect(t).toContain('issue_read(method="get_comments", owner="brand-bridge-media", repo="bbm-work", issue_number=261)')
  expect(t).toContain('gh api "repos/brand-bridge-media/bbm-work/issues/261/comments')
})

test('logic: after a comment read of the same issue the write passes; another issue does not count', () => {
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 5 }, ['bbm-work#5']).kind).toBe('allow')
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 5 }, ['bbm-work#6']).kind).toBe('deny')
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 5 }, ['bbm-health-issues#5']).kind).toBe('deny')
})

test('logic: issue edits and closes count as writes; creating an issue does not', () => {
  expect(judge(`${G}issue_write`, { method: 'update', owner: O, repo: 'bbm-health-issues', issue_number: 9, state: 'closed' }, []).kind).toBe('deny')
  expect(judge(`${G}issue_write`, { method: 'create', owner: O, repo: 'bbm-work', title: 't' }, []).kind).toBe('allow')
  expect(judge(`${G}issue_write`, { owner: O, repo: 'bbm-work', issue_number: 9, state: 'closed' }, []).kind).toBe('deny')
})

test('logic: valid cases pass: PRs and other repos, other owners, reads, plain shell', () => {
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-infrastructure', issue_number: 5898 }, []).kind).toBe('allow')
  expect(judge(`${G}add_issue_comment`, { owner: 'someone', repo: 'bbm-work', issue_number: 1 }, []).kind).toBe('allow')
  expect(judge(`${G}issue_read`, { method: 'get', owner: O, repo: 'bbm-work', issue_number: 1 }, []).kind).toBe('allow')
  expect(judge('Bash', { command: 'ls -la' }, []).kind).toBe('allow')
})

test('logic: gh api — comment POST and PATCH close are writes, a comments GET is a read', () => {
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments -f body=hi`)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: true }])
  expect(ghCalls(`gh api -X PATCH repos/${O}/bbm-work/issues/12 -f state=closed`)[0]?.writes).toBe(true)
  expect(ghCalls(`gh api "repos/${O}/bbm-work/issues/12/comments?per_page=100" --jq '.[-1].body'`)).toEqual([{ issue: 'bbm-work#12', readsComments: true, writes: false }])
  expect(ghCalls(`gh api -X GET repos/${O}/bbm-work/issues/12/comments -f per_page=100`)[0]).toEqual({ issue: 'bbm-work#12', readsComments: true, writes: false })
  expect(ghCalls(`gh api repos/${O}/bbm-infrastructure/issues/12/comments -f body=x`)).toEqual([])
  expect(readsOf('Bash', { command: `gh api repos/${O}/bbm-work/issues/3/comments` })).toEqual(['bbm-work#3'])
})

test('logic: an unusable issue number on a tracker write is refused, never passed', () => {
  for (const n of [{}, 'abc', -1, 1.5, '']) {
    const v = judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: n, body: 'x' }, [])
    expect(v.kind).toBe('deny')
    expect((v as any).text).toContain('not a plain positive number')
  }
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: '12', body: 'x' }, ['bbm-work#12']).kind).toBe('allow')
  expect(readsOf(`${G}issue_read`, { method: 'get_comments', owner: O, repo: 'bbm-work', issue_number: {} })).toEqual([])
  expect(judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: {}, body: 'x' }, ['bbm-work#?bad-issue-number']).kind).toBe('deny')
})

test('logic: input piped or redirected into gh api is a write, never a read, unless the method is GET', () => {
  const piped = `printf '{"body":"x"}' | gh api repos/${O}/bbm-work/issues/12/comments`
  expect(ghCalls(piped)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: true }])
  expect(judge('Bash', { command: piped }, []).kind).toBe('deny')
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments < body.json`)[0]?.writes).toBe(true)
  expect(ghCalls(`echo hi | gh api -X GET repos/${O}/bbm-work/issues/12/comments`)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: false }])
  expect(ghCalls(`true || gh api repos/${O}/bbm-work/issues/12/comments`)[0]?.readsComments).toBe(false)
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments || true`)[0]?.readsComments).toBe(false)
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments && echo ok`)[0]?.readsComments).toBe(true)
  expect(ghCalls(`true || gh api repos/${O}/bbm-work/issues/12/comments -f body=x`)[0]?.writes).toBe(true)
})

test('logic: a read earlier in the same command covers the write; a read after it does not', () => {
  const ok = `gh api repos/${O}/bbm-work/issues/7/comments --jq '.[-1].body' && gh api repos/${O}/bbm-work/issues/7/comments -f body=done`
  expect(judge('Bash', { command: ok }, []).kind).toBe('allow')
  const late = `gh api repos/${O}/bbm-work/issues/7/comments -f body=done && gh api repos/${O}/bbm-work/issues/7/comments`
  expect(judge('Bash', { command: late }, []).kind).toBe('deny')
})

test('logic: shadow through SHADOW_UNTIL inclusive, enforced the day after', () => {
  expect(inShadow(Date.parse(`${SHADOW_UNTIL}T23:59:59Z`))).toBe(true)
  expect(inShadow(Date.parse(AFTER))).toBe(false)
})

test('enforced: a write with no read is refused before the tool runs, prefixed and toasted', async ($: any, on: any) => {
  const w = world(on, AFTER)
  const r: any = await $.tool.call(comment('bbm-work', 261))
  expect(denied(r)).toContain('[mod:issue-read-before-write] REFUSED')
  expect(w.reached.length).toBe(0)
  expect(w.toasts.length).toBe(1)
})

test('enforced: a write after get_comments of the same issue reaches the tool silently', async ($: any, on: any) => {
  const w = world(on, AFTER)
  await $.tool.call(getComments('bbm-work', 261))
  await $.tool.call(comment('bbm-work', 261))
  expect(w.reached).toEqual([`${G}issue_read`, `${G}add_issue_comment`])
  expect(w.toasts.length).toBe(0)
})

test('enforced: a gh api comment read counts for a later MCP write', async ($: any, on: any) => {
  const w = world(on, AFTER)
  await $.tool.call({ tool: 'Bash', command: `gh api repos/${O}/bbm-health-issues/issues/42/comments --jq '.[-1]'` })
  await $.tool.call({ tool: `${G}issue_write`, method: 'update', owner: O, repo: 'bbm-health-issues', issue_number: 42, state: 'closed' })
  expect(w.reached.length).toBe(2)
  expect(w.toasts.length).toBe(0)
})

test('shadow: the write runs, with a would-deny note and a toast', async ($: any, on: any) => {
  const w = world(on, DURING)
  const r: any = await $.tool.call(comment('bbm-work', 9))
  expect(w.reached).toEqual([`${G}add_issue_comment`])
  expect(String((r.context ?? []).join(' '))).toContain('SHADOW would-deny')
  expect(w.toasts.length).toBe(1)
})

test('other tools, PR comments and plain shell commands are ignored', async ($: any, on: any) => {
  const w = world(on, AFTER)
  await $.tool.call({ tool: 'Bash', command: 'git status' })
  await $.tool.call({ tool: `${G}add_issue_comment`, owner: O, repo: 'bbm-infrastructure', issue_number: 5898, body: 'x' })
  await $.tool.call({ tool: 'mcp__Atlassian_MCP__addOrEditJiraIssueComment', issueIdOrKey: 'LC-1' })
  expect(w.reached.length).toBe(3)
  expect(w.toasts.length).toBe(0)
})
