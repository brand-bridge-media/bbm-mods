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
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments -f body=hi`)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: true, posted: true }])
  expect(ghCalls(`gh api -X PATCH repos/${O}/bbm-work/issues/12 -f state=closed`)[0]?.writes).toBe(true)
  expect(ghCalls(`gh api "repos/${O}/bbm-work/issues/12/comments?per_page=100" --jq '.[-1].body'`)).toEqual([{ issue: 'bbm-work#12', readsComments: true, writes: false, posted: false }])
  expect(ghCalls(`gh api -X GET repos/${O}/bbm-work/issues/12/comments -f per_page=100`)[0]).toEqual({ issue: 'bbm-work#12', readsComments: true, writes: false, posted: false })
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
  expect(ghCalls(piped)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: true, posted: false }])
  expect(judge('Bash', { command: piped }, []).kind).toBe('deny')
  expect(ghCalls(`gh api repos/${O}/bbm-work/issues/12/comments < body.json`)[0]?.writes).toBe(true)
  expect(ghCalls(`echo hi | gh api -X GET repos/${O}/bbm-work/issues/12/comments`)).toEqual([{ issue: 'bbm-work#12', readsComments: false, writes: false, posted: false }])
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

// WORK-2932: the shapes behind the false notes of 2026-12-23, as the session ran them (paths and text shortened).
const P = `repos/${O}/bbm-work/issues`

test('logic: a comment read is not a write because the NEXT command holds a heredoc, a redirect or -f', () => {
  for (const next of [`; python3 - <<'E'\nprint(1)\nE`, `\npython3 - <<'E'\nprint(1)\nE`, `\nwc -l < notes.txt`, `;grep -F x notes.txt`, `|jq -f prog.jq`]) {
    const cmd = `gh api ${P}/87/comments -q '.[]|.created_at+" "+(.body[0:600])'${next}`
    expect(ghCalls(cmd)).toEqual([{ issue: 'bbm-work#87', readsComments: true, writes: false, posted: false }])
    expect(judge('Bash', { command: cmd }, []).kind).toBe('allow')
  }
  // Quoted text is not shell: a jq program may hold <, ; | or -f.
  for (const jq of [`'.[] | select(.id < 5) | .body'`, `'.[]; .x || .y'`, `".[] | \"a -f b\""`]) {
    expect(readsOf('Bash', { command: `gh api ${P}/87/comments --jq ${jq}` })).toEqual(['bbm-work#87'])
  }
  expect(readsOf('Bash', { command: `last=$(gh api ${P}/87/comments --jq '.[-1].body')` })).toEqual(['bbm-work#87'])
  expect(readsOf('Bash', { command: `gh api -H A:$(cat t) ${P}/87/comments; python3 - <<'E'` })).toEqual(['bbm-work#87'])
})

test('logic: a real write is still a write when its command spans lines, quotes or substitutions', () => {
  for (const cmd of [
    `gh api ${P}/87/comments \\\n  -f body=hi`,
    `gh api -X POST "${P}/87/comments" --input - <<'E'\n{"body":"x"}\nE`,
    `gh api ${P}/87/comments -f body="one; two | three\nfour"; echo ok`,
    `gh api -H Authorization:$(cat t | head -1) ${P}/87/comments -f body=x`,
    `url=$(gh api ${P}/87/comments -F body=@$S/c.md --jq .html_url)`,
    `echo a;gh api -X PATCH ${P}/87 -f state=closed`,
  ]) expect(judge('Bash', { command: cmd }, []).kind).toBe('deny')
  // A masked read earns nothing, spaces or not.
  for (const cmd of [`gh api ${P}/87/comments||true`, `x=$(gh api ${P}/87/comments) || true`, `false||gh api ${P}/87/comments`]) {
    expect(readsOf('Bash', { command: cmd })).toEqual([])
  }
})

test('logic: a loop over written-out numbers counts for each number, reads and writes alike', () => {
  const read = `for n in 69 102 443; do gh api ${P}/$n --jq .title; gh api "${P}/\${n}/comments?per_page=100" --jq '.[-1].body'; done; echo done`
  expect(readsOf('Bash', { command: read })).toEqual(['bbm-work#69', 'bbm-work#102', 'bbm-work#443'])
  expect(readsOf('Bash', { command: `for i in 5 6\ndo\n  gh api ${P}/$i/comments\ndone` })).toEqual(['bbm-work#5', 'bbm-work#6'])
  const write = `for n in 7 8; do gh api ${P}/$n/comments -f body=done; done`
  expect(judge('Bash', { command: write }, ['bbm-work#7', 'bbm-work#8']).kind).toBe('allow')
  expect((judge('Bash', { command: write }, ['bbm-work#7']) as any).text).toContain("bbm-work#8's comments")
  // Unknown numbers stay unknown; $n2 is another variable.
  for (const cmd of [`for n in $LIST; do gh api ${P}/$n/comments; done`, `for n in 5 6; do gh api ${P}/$n2/comments; done`, `gh api ${P}/$n/comments`]) {
    expect(readsOf('Bash', { command: cmd })).toEqual([])
  }
})

test("logic: the session's own comment counts as a read; an edit, a close or a masked post does not", () => {
  expect(readsOf('Bash', { command: `gh api ${P}/31/comments -F body=@c.md --jq .html_url` })).toEqual(['bbm-work#31'])
  expect(readsOf('Bash', { command: `gh api -X POST ${P}/31/comments --input c.json` })).toEqual(['bbm-work#31'])
  expect(readsOf(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 31, body: 'x' })).toEqual(['bbm-work#31'])
  for (const cmd of [`gh api -X PATCH ${P}/31 -f state=closed`, `gh api ${P}/31/comments -f body=x || true`, `gh api -X DELETE ${P}/31/comments`]) {
    expect(readsOf('Bash', { command: cmd })).toEqual([])
  }
  expect(readsOf(`${G}issue_write`, { method: 'update', owner: O, repo: 'bbm-work', issue_number: 31, state: 'closed' })).toEqual([])
  expect(readsOf(`${G}add_issue_comment`, { owner: O, repo: 'bbm-infrastructure', issue_number: 31, body: 'x' })).toEqual([])
})

test('logic: the refusal names the forms the guard can see, and that the list is its own record', () => {
  const t = (judge(`${G}add_issue_comment`, { owner: O, repo: 'bbm-work', issue_number: 261 }, []) as any).text
  expect(t).toContain('for n in 12 13; do gh api')
  expect(t).toContain('Python script')
  expect(t).toContain('Recorded so far in this session: none')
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

test('enforced: a read loop covers the later writes, and an unread issue is still refused', async ($: any, on: any) => {
  const w = world(on, AFTER)
  await $.tool.call({ tool: 'Bash', command: `for n in 69 102; do gh api ${P}/$n/comments --jq '.[-1].body'; done` })
  await $.tool.call({ tool: 'Bash', command: `gh api ${P}/69/comments -F body=@c.md` })
  await $.tool.call(comment('bbm-work', 102))
  expect(w.reached.length).toBe(3)
  expect(w.toasts.length).toBe(0)
  expect(denied(await $.tool.call({ tool: 'Bash', command: `for n in 69 103; do gh api ${P}/$n/comments -f body=x; done` }))).toContain("bbm-work#103's comments")
  expect(w.reached.length).toBe(3)
})

test("shadow: the second comment on an issue is silent, the session's own first one counts", async ($: any, on: any) => {
  const w = world(on, DURING)
  await $.tool.call(comment('bbm-work', 2911))
  await $.tool.call({ tool: `${G}issue_write`, method: 'update', owner: O, repo: 'bbm-work', issue_number: 2911, state: 'closed' })
  expect(w.reached.length).toBe(2)
  expect(w.toasts.length).toBe(1)
})

test('a failed comment earns no read credit', async ($: any, on: any) => {
  on('clock.now', () => ({ value: Date.parse(DURING) }) as any)
  const toasts: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', () => ({ result: 'not found', text: 'not found', isError: true }) as any)
  await $.tool.call(comment('bbm-work', 12))
  await $.tool.call(comment('bbm-work', 12))
  expect(toasts.length).toBe(2)
})

// $.state is emptied by a container restart; $.store is not (LC-2043). Without the save, a long thread that had read an
// issue was told "none" after its container restarted.
function store(on: any, sid: string, saved?: unknown) {
  const data: Record<string, any> = saved === undefined ? {} : { reads: saved }
  on('store.get', ((_$: any, e: any) => ({ value: data[e.key] })) as any)
  on('store.set', ((_$: any, e: any) => { data[e.key] = e.value; return { value: undefined } }) as any)
  on('session.id', (() => ({ value: sid })) as any)
  return data
}

test('restart: reads are saved with the session id, on top of those saved before', async ($: any, on: any) => {
  const data = store(on, 'session_a', { sessionId: 'session_a', reads: ['bbm-work#5'] })
  world(on, AFTER)
  await $.tool.call(getComments('bbm-work', 6))
  expect(data.reads).toEqual({ sessionId: 'session_a', reads: ['bbm-work#5', 'bbm-work#6'] })
})

test('restart: a read saved by this session covers a write after the restart', async ($: any, on: any) => {
  store(on, 'session_a', { sessionId: 'session_a', reads: ['bbm-work#261', 7, null] })
  const w = world(on, AFTER)
  await $.tool.call(comment('bbm-work', 261))
  expect(w.reached.length).toBe(1)
  expect(denied(await $.tool.call(comment('bbm-work', 262)))).toContain('Recorded so far in this session: bbm-work#261.')
})

test("restart: another session's saved reads never cover a write", async ($: any, on: any) => {
  store(on, 'session_b', { sessionId: 'session_a', reads: ['bbm-work#261'] })
  world(on, AFTER)
  expect(denied(await $.tool.call(comment('bbm-work', 261)))).toContain('REFUSED')
})

test('restart: with no readable session id nothing is restored or saved', async ($: any, on: any) => {
  const data = store(on, '', { sessionId: '', reads: ['bbm-work#261'] })
  world(on, AFTER)
  expect(denied(await $.tool.call(comment('bbm-work', 261)))).toContain('REFUSED')
  await $.tool.call(getComments('bbm-work', 6))
  expect(data.reads.reads).toEqual(['bbm-work#261'])
})

test('restart: a store that is down leaves the guard working and its last save alone', async ($: any, on: any) => {
  const data: Record<string, any> = { reads: { sessionId: 'session_a', reads: ['bbm-work#5'] } }
  on('store.get', (() => { throw new Error('store down') }) as any)
  on('store.set', ((_$: any, e: any) => { data[e.key] = e.value; return { value: undefined } }) as any)
  on('session.id', (() => ({ value: 'session_a' })) as any)
  const w = world(on, AFTER)
  await $.tool.call(getComments('bbm-work', 6))
  await $.tool.call(comment('bbm-work', 6))
  expect(w.reached.length).toBe(2)
  expect(denied(await $.tool.call(comment('bbm-work', 7)))).toContain('REFUSED')
  expect(data.reads.reads).toEqual(['bbm-work#5'])
})
