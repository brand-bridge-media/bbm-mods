import { test, expect, mock } from 'claude-code/testing'

import { bashPublishViolation, reviewPublishItems } from '../hooks/register'
import { AUDIT_RUNS_ARGV, auditedSlugs, judgeReviews, parseRuns } from '../hooks/review_publish'

// Rule 8 (bbm-work#3175): a hands-on review goes live from a session only with a passing staging audit that started
// after its last edit AND the operator's yes on the permission prompt. Every other case is refused.

const TOOL = 'mcp__Webflow__data_publish_tool'
const CMS = 'mcp__Webflow__data_cms_tool'
const REVIEWS = '65fa33419d90d967c68a0961'
const BRANDS = '65fa33419d90d967c68a0965'
const BLOG = '65fa33419d90d967c68a0964'
const R1 = 'aaaaaaaaaaaaaaaaaaaaaaa1'
const R2 = 'aaaaaaaaaaaaaaaaaaaaaaa2'
const NOW = Date.parse('2026-12-26T06:00:00Z')
const EDITED = '2026-12-26T05:02:45.131Z'

const item = (id: string, slug: string, over: object = {}) =>
  ({ id, lastUpdated: EDITED, lastPublished: EDITED, isArchived: false, isDraft: false, fieldData: { name: 'N', slug }, ...over })
const run = (over: object = {}) => ({
  title: 'Review audit staging [kova-review, lido-review]', branch: 'main', event: 'workflow_dispatch', status: 'completed',
  conclusion: 'success', started: '2026-12-26T05:08:26Z', url: 'https://github.com/x/runs/1', ...over,
})
const publish = (ids: string[], collection = REVIEWS) =>
  ({ tool: TOOL, actions: [{ label: 'p', publish_collection_items: { collection_id: collection, request: { items: ids.map(id => ({ id })) } } }] })
const readItems = { tool: CMS, actions: [{ label: 'r', list_collection_items: { collection_id: REVIEWS, request: { limit: 10 } } }] }

type World = { published: number; argv: string[][]; asked: string[] }
/** `answer` is the operator's: a PermissionRequest answer stands in for the tap. */
function world(on: any, o: { items?: object[]; runs?: object[]; gh?: object; answer?: 'allow' | 'deny' | 'none' } = {}): World {
  const w: World = { published: 0, argv: [], asked: [] }
  mock.clock(on, { now: NOW })
  on('ui.toast', () => ({ value: undefined }) as any)
  on('process.run', (_$: any, e: any) => {
    w.argv.push([...e.argv])
    return { value: o.gh ?? { exitCode: 0, stdout: JSON.stringify(o.runs ?? [run()]), stderr: '' } } as any
  })
  on('tool.check', () => ({ decision: 'allow' }) as any)
  on('classic.PermissionRequest', (_$: any, e: any) => {
    w.asked.push(JSON.stringify(e))
    if ((o.answer ?? 'allow') === 'none') return {} as any
    return { decision: { behavior: o.answer ?? 'allow' } } as any
  })
  on('tool.call', (_$: any, e: any) => {
    const a = e.actions?.[0] ?? {}
    if (a.list_collection_items) {
      return { result: 'ok', text: JSON.stringify({ action: 'list_collection_items', result: { items: o.items ?? [item(R1, 'kova-review'), item(R2, 'lido-review')] } }) } as any
    }
    if (a.publish_collection_items) w.published++
    return { result: 'ok', text: 'ok' } as any
  })
  return w
}

test('valid: a read, a green staging audit after the last edit, and every review in it: the call goes on to the ask', async ($: any, on: any) => {
  const w = world(on)
  await $.tool.call(readItems as any)
  const r: any = await $.tool.call(publish([R1, R2]) as any)
  expect(r.deny).toBeUndefined()
  expect(w.published).toBe(1)
  expect(w.argv).toEqual([AUDIT_RUNS_ARGV])
  expect(String(r.context)).toContain('PASS kova-review')
  expect(String(r.context)).toContain('PASS lido-review')
})

test("the operator's yes: tool.check always asks, names the reviews, and never answers for them", async ($: any, on: any) => {
  world(on)
  await $.tool.call(readItems as any)
  const c: any = await $.tool.check({ tool: TOOL, input: { actions: publish([R1, R2]).actions } } as any)
  expect(c.decision).toBe('ask')
  expect(c.reason).toMatch(/^\[mod:refresh-run-guard\] Publish 2 reviews to livingcozy\.com\? kova-review, lido-review\./)
})

test('a refusal beneath the ask stands', async ($: any, on: any) => {
  on('tool.check', () => ({ decision: 'deny', reason: 'blocked by a rule' }) as any)
  const c: any = await $.tool.check({ tool: TOOL, input: { actions: publish([R1]).actions } } as any)
  expect(c.decision).toBe('deny')
  expect(c.reason).toContain('blocked by a rule')
})

for (const [name, o, want] of [
  ['no audit names it', { runs: [run({ title: 'Review audit staging [other-review]' })] }, 'no staging audit names this review'],
  ['only a live audit', { runs: [run({ title: 'Review audit live [kova-review]' })] }, 'no staging audit names this review'],
  ['an audit from before the names carried slugs', { runs: [run({ title: 'Review audit (on-demand)' })] }, 'no staging audit names this review'],
  ['an audit from another branch', { runs: [run({ branch: 'claude/x' })] }, 'no staging audit names this review'],
  ['a failed audit', { runs: [run({ conclusion: 'failure' })] }, 'did not pass'],
  ['a pass followed by a newer block', { runs: [run(), run({ conclusion: 'failure', started: '2026-12-26T05:30:00Z' })] }, 'did not pass'],
  ['an audit still running', { runs: [run({ status: 'in_progress', conclusion: null })] }, 'has not finished'],
  ['an edit after the audit started', { items: [item(R1, 'kova-review', { lastUpdated: '2026-12-26T05:08:27Z' })] }, 'edited after'],
  ['an audit over a day old', { items: [item(R1, 'kova-review', { lastUpdated: '2026-12-20T00:00:00Z' })], runs: [run({ started: '2026-12-25T05:59:59Z' })] }, 'over 24 hours old'],
  ['a draft', { items: [item(R1, 'kova-review', { isDraft: true })] }, 'archived or a draft'],
  ['an archived review', { items: [item(R1, 'kova-review', { isArchived: true })] }, 'archived or a draft'],
  ['no last-edit time', { items: [item(R1, 'kova-review', { lastUpdated: undefined })] }, 'no last-edit time'],
  ['no slug', { items: [item(R1, '')] }, 'no usable slug'],
  ['GitHub refused the read', { gh: { exitCode: 1, stdout: '[]', stderr: '' } }, 'could not be read from GitHub'],
  ['GitHub answered junk', { gh: { exitCode: 0, stdout: '{', stderr: '' } }, 'could not be read from GitHub'],
] as [string, any, string][]) {
  test(`refused: ${name}`, async ($: any, on: any) => {
    const w = world(on, o)
    await $.tool.call(readItems as any)
    const r: any = await $.tool.call(publish([R1]) as any)
    expect(r.deny).toMatch(/^\[mod:refresh-run-guard\] Review publish refused/)
    expect(r.deny).toContain(want)
    expect(w.published).toBe(0)
  })
}

test('refused: never read, read before the last write, or one review of two without an audit', async ($: any, on: any) => {
  const w = world(on, { runs: [run({ title: 'Review audit staging [kova-review]' })] })
  expect(((await $.tool.call(publish([R1]) as any)) as any).deny).toContain('has not read the review')
  await $.tool.call(readItems as any)
  const mixed = ((await $.tool.call(publish([R1, R2]) as any)) as any).deny
  expect(mixed).toContain('PASS kova-review')
  expect(mixed).toContain('BLOCK lido-review')
  await $.tool.call({ tool: CMS, actions: [{ label: 'w', update_collection_items: { collection_id: REVIEWS, request: { items: [{ id: R1, fieldData: { name: 'x' } }] } } }] } as any)
  expect(((await $.tool.call(publish([R1]) as any)) as any).deny).toContain('has not read the review')
  expect(w.published).toBe(0)
})

test('refused: a review beside anything else, a locale list, a site publish; articles stay a human click', async ($: any, on: any) => {
  const w = world(on)
  await $.tool.call(readItems as any)
  const two = { tool: TOOL, actions: [...publish([R1]).actions, ...publish([R2], BRANDS).actions] }
  expect(((await $.tool.call(two as any)) as any).deny).toContain('call of its own')
  const loc = { tool: TOOL, actions: [{ publish_collection_items: { collection_id: REVIEWS, request: { items: [{ id: R1, cmsLocaleIds: ['l'] }] } } }] }
  expect(((await $.tool.call(loc as any)) as any).deny).toContain('call of its own')
  expect(((await $.tool.call(publish([R1], BLOG) as any)) as any).deny).toContain('human click')
  expect((await $.tool.check({ tool: TOOL, input: { actions: two.actions } } as any) as any).decision).toBe('deny')
  expect(w.published).toBe(0)
})

test('the pure parts: shape, run names, GitHub answers, a stale read', () => {
  expect(reviewPublishItems(publish([R1]))).toEqual([{ collection: REVIEWS, id: R1 }])
  expect(reviewPublishItems(publish([R1], BRANDS))).toBeNull()
  expect(auditedSlugs(run() as any)).toEqual(['kova-review', 'lido-review'])
  expect(auditedSlugs(run({ title: 'Review audit staging [kova-review, lido-re' }) as any)).toEqual([])
  expect(auditedSlugs(run({ event: 'push' }) as any)).toEqual([])
  expect(parseRuns({ exitCode: 0, stdout: '{"a":1}' })).toBeNull()
  expect(parseRuns(undefined)).toBeNull()
  const seen = { [R1]: { slug: 'kova-review', lastUpdated: EDITED, isArchived: false, isDraft: false, readAt: NOW - 3_600_000 } }
  expect(judgeReviews([R1], seen, [run()] as any, NOW)[0].verdict).toBe('PASS')
  expect(judgeReviews([R1], seen, [run()] as any, NOW + 1)[0].reason).toContain('over 60 minutes old')
})

// The false match: an issue whose TEXT names the publish action is not a publish.
const BODY = "**What I saw.** `publish_collection_items` was refused; it's from api.webflow.com/v2/x/publish\npython3 x.py; make sure\n"
const FILE = 'gh api repos/brand-bridge-media/bbm-work/issues'
test('valid: filing or commenting on an issue whose text names the publish action', () => {
  for (const cmd of [
    `${FILE} -f title="Guard refuses" -f body="$(cat <<'EOF'\n${BODY}EOF\n)"`,
    `gh api -X PATCH repos/a/b/issues/5 -f body="$(cat <<'EOF'\n${BODY}EOF\n)" --jq .html_url`,
    `cat > /tmp/b.md <<'EOF'\n${BODY}EOF\n${FILE}/12/comments -F body=@/tmp/b.md --jq .html_url`,
  ]) expect(bashPublishViolation(cmd)).toBeNull()
})
test('bad: the same shapes with something that runs stay refused', () => {
  const call = 'curl -X POST https://api.webflow.com/v2/sites/a/publish'
  for (const cmd of [
    `${FILE} -f body="$(cat <<'EOF'\nhello\nEOF\n)"; ${call}`,
    `${FILE} -f body="$(cat <<'EOF'\nhello\nEOF\n)"\n${call}`,
    `${FILE} -f body='"$(cat <<'EOF'\n'; ${call}; '\nEOF\n)"'`, // the quote before $( closes nothing: the body is code
    `${FILE} -f body="$(cat <<EOF\n$(${call})\nEOF\n)"`, // an unquoted terminator expands its body
    `${FILE} -f body="$(${call})"`,
    `cat > /tmp/b.sh <<'EOF'\n${call}\nEOF\n${FILE} -F body=@/tmp/b.sh && bash /tmp/b.sh`,
    `cat > /tmp/b.sh <<'EOF'\n${call}\nEOF\ngh extension exec x`,
    `cat > /tmp/b.sh <<'EOF'\n${call}\nEOF\ngh api repos/a/b/contents/x > /tmp/c`,
    `cat > /tmp/b <<'EOF'\n${call}\nEOF\n${FILE} > /tmp/c`,
    `cat > /tmp/b <<'EOF'\n${call}\nEOF\ngh api repos/a/b/actions/workflows/x.yml/dispatches -F ref=main`, // can start code
  ]) expect(`${bashPublishViolation(cmd)} <- ${cmd}`).toContain('publishes to Webflow')
})
