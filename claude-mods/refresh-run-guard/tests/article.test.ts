import { test, expect, mock } from 'claude-code/testing'

import { articlePublishItems, runSqlId } from '../hooks/register'
import { articleAsk, judgeArticle, runSql } from '../hooks/article_publish'

// Rule 9 (bbm-work#3322): a refresh run's article and its own cards go live from a session only with the operator's
// recorded yes, a full Pass A that started after the last edit, and the operator's Allow. Every other case is refused.

const TOOL = 'mcp__Webflow__data_publish_tool'
const CMS = 'mcp__Webflow__data_cms_tool'
const SQL = 'mcp__Supabase__execute_sql'
const PROJECT = 'tlcbwwgfqnasmiipgmmd'
const BLOG = '65fa33419d90d967c68a0964'
const BPD = '66148a432b8b6c7bed3c0eb7'
const BRANDS = '65fa33419d90d967c68a0965'
const A1 = 'aaaaaaaaaaaaaaaaaaaaaaa1'
const A2 = 'aaaaaaaaaaaaaaaaaaaaaaa2'
const C1 = 'ccccccccccccccccccccccc1'
const C2 = 'ccccccccccccccccccccccc2'
const NOW = Date.parse('2026-12-29T20:00:00Z')
const EDITED = '2026-12-29T19:00:00.500Z'
const STARTED = '2026-12-29T19:20:00.123456+00:00'
const YES = Date.parse('2026-12-29T19:30:08Z')

const card = (id: string, over: any = {}, fd: object = {}) =>
  ({ id, lastUpdated: EDITED, lastPublished: '2026-12-01T00:00:00Z', isArchived: false, isDraft: false, fieldData: { name: `Card ${id.slice(-1)}`, 'blog-post': A1, ...fd }, ...over })
const article = (over: any = {}, fd: object = {}) =>
  ({ id: A1, lastUpdated: EDITED, lastPublished: '2026-12-01T00:00:00Z', isArchived: false, isDraft: false, fieldData: { name: 'Best Velvet', 'best-products': [C1, C2], ...fd }, ...over })
const passA = (over: object = {}) => ({ verdict: 'PASS', scope: 'full', counts: { blocking: 0, not_checked: 0 }, started_at: STARTED, ...over })
const row = (over: object = {}) => ({
  webflow_id: A1, run_id: 'r1', article_slug: 'velvet-sofa', status: 'queued', pass_a: passA(),
  decision_status: 'answered', decision_answer: { publish: true, remake: [] }, answered_by: 'operator', answered_ms: YES, cards: [C1, C2], ...over,
})
const act = (collection: string, ids: string[]) => ({ label: 'p', publish_collection_items: { collection_id: collection, request: { items: ids.map(id => ({ id })) } } })
const call = (...actions: object[]) => ({ tool: TOOL, actions })
const WHOLE = call(act(BPD, [C1, C2]), act(BLOG, [A1]))
const list = (collection: string) => ({ tool: CMS, actions: [{ label: 'r', list_collection_items: { collection_id: collection, request: { limit: 20 } } }] })

type Opts = { cards?: object[]; articles?: object[]; rows?: object[]; query?: string; project?: string; beneath?: object }
type World = { published: number; clock: any; opts: Opts }
function world(on: any, o: Opts = {}): World {
  const w: World = { published: 0, clock: mock.clock(on, { now: NOW }), opts: o }
  on('ui.toast', () => ({ value: undefined }) as any)
  on('tool.check', (_$: any, e: any) => ((e.tool === TOOL && o.beneath) || { decision: 'allow' }) as any)
  on('classic.PermissionRequest', () => ({ decision: { behavior: 'allow' } }) as any)
  on('tool.call', (_$: any, e: any) => {
    if (e.query) {
      // The connector's real answer: the rows sit inside a `result` string, after prose.
      return { result: 'ok', text: JSON.stringify({ result: `Below is the result.\n<untrusted-data-1>\n${JSON.stringify(w.opts.rows ?? [row()])}\n</untrusted-data-1>` }) } as any
    }
    const a = e.actions?.[0] ?? {}
    if (a.list_collection_items) {
      const items = a.list_collection_items.collection_id === BLOG ? (w.opts.articles ?? [article()]) : (w.opts.cards ?? [card(C1), card(C2)])
      return { result: 'ok', text: JSON.stringify({ action: 'list_collection_items', result: { items } }) } as any
    }
    if (a.publish_collection_items) w.published++
    return { result: 'ok', text: 'ok' } as any
  })
  return w
}
async function readAll($: any, o: Opts = {}) {
  await $.tool.call(list(BPD))
  await $.tool.call(list(BLOG))
  await $.tool.call({ tool: SQL, project_id: o.project ?? PROJECT, query: o.query ?? runSql(A1) })
}
const check = ($: any, c: any) => $.tool.check({ tool: TOOL, input: { actions: c.actions } })

test('valid: the cards then the article, approved and audited after the last edit, go on to the ask', async ($: any, on: any) => {
  const w = world(on)
  await readAll($)
  const r: any = await $.tool.call(WHOLE)
  expect(r.deny).toBeUndefined()
  expect(w.published).toBe(1)
  expect(String(r.context)).toContain('PASS Best Velvet')
  expect(String(r.context)).toContain('PASS Card 1')
  // The reads are void after a publish.
  expect(((await $.tool.call(WHOLE)) as any).deny).toContain('has not read')
})

test("the operator's Allow is always asked, and the prompt names what is published and any edit after the yes", async ($: any, on: any) => {
  const w = world(on)
  await readAll($)
  const c: any = await check($, WHOLE)
  expect(c.decision).toBe('ask')
  expect(c.reason).toMatch(/^\[mod:refresh-run-guard\] Publish 2 cards and the article of velvet-sofa to livingcozy\.com\? Your yes was recorded 2026-12-29 19:30 UTC\. Nothing was edited/)
  w.opts = { cards: [card(C1, { lastUpdated: '2026-12-29T19:35:00Z' }), card(C2)], rows: [row({ pass_a: passA({ started_at: '2026-12-29T19:40:00Z' }) })] }
  await readAll($)
  expect(((await check($, WHOLE)) as any).reason).toContain('EDITED SINCE THAT YES: Card 1.')
})

test('a refusal beneath the ask stands, and no ask is shown for a publish the evidence does not support', async ($: any, on: any) => {
  world(on, { beneath: { decision: 'deny', reason: 'blocked by a rule' } })
  expect(((await check($, WHOLE)) as any).reason).toContain('Article publish refused')
  await readAll($)
  expect(((await check($, WHOLE)) as any).reason).toContain('blocked by a rule')
})

test('valid: the cards alone, and then the article alone once every card reads as live', async ($: any, on: any) => {
  const w = world(on)
  await readAll($)
  expect(((await $.tool.call(call(act(BPD, [C1, C2])))) as any).deny).toBeUndefined()
  w.opts = { cards: [card(C1, { lastPublished: EDITED }), card(C2, { lastPublished: EDITED })] }
  await readAll($)
  expect(((await $.tool.call(call(act(BLOG, [A1])))) as any).deny).toBeUndefined()
  expect(w.published).toBe(2)
})

const LATE = '2026-12-29T19:20:00.124Z'
for (const [name, o, want] of [
  ['no publish decision', { rows: [row({ decision_status: null, decision_answer: null, answered_by: null, answered_ms: null })] }, "operator's yes is missing"],
  ['the decision is still open', { rows: [row({ decision_status: 'open', decision_answer: null })] }, 'is open, not answered'],
  ['the decision was withdrawn', { rows: [row({ decision_status: 'withdrawn' })] }, 'is withdrawn, not answered'],
  ['the operator said no', { rows: [row({ decision_answer: { publish: false, remake: [] } })] }, 'not a yes to publish'],
  ['a yes that is not the word true', { rows: [row({ decision_answer: { publish: 'true' } })] }, 'not a yes to publish'],
  ['a yes that also asks for remakes', { rows: [row({ decision_answer: { publish: true, remake: ['hero'] } })] }, 'asks for changes'],
  ['a yes to keep it staged', { rows: [row({ decision_answer: { publish: true, keep_staged: true } })] }, 'keep the page staged'],
  ['answered by something else', { rows: [row({ answered_by: 'engine' })] }, 'not answered by the operator'],
  ['no answer time', { rows: [row({ answered_ms: null })] }, 'no answer time'],
  ['no Pass A', { rows: [row({ pass_a: { verdict: null, scope: null, counts: null, started_at: null } })] }, 'no Pass A receipt'],
  ['Pass A blocked', { rows: [row({ pass_a: passA({ verdict: 'BLOCK' }) })] }, 'Pass A is BLOCK'],
  ['Pass A with a blocking finding', { rows: [row({ pass_a: passA({ counts: { blocking: 1, not_checked: 0 } }) })] }, 'blocking findings'],
  ['Pass A of the data half only', { rows: [row({ pass_a: passA({ scope: 'data' }) })] }, 'did not check everything'],
  ['Pass A with something unchecked', { rows: [row({ pass_a: passA({ counts: { blocking: 0, not_checked: 1 } }) })] }, 'did not check everything'],
  ['Pass A with no start time', { rows: [row({ pass_a: passA({ started_at: null }) })] }, 'does not say when it started'],
  ['Pass A over a day old', { cards: [card(C1, { lastUpdated: '2026-12-20T00:00:00Z' })], rows: [row({ pass_a: passA({ started_at: '2026-12-28T19:59:59Z' }) })] }, 'over 24 hours old'],
  ['the run is closed', { rows: [row({ status: 'done' })] }, 'is not open'],
  ['no open run', { rows: [] }, 'has not read the open refresh run'],
  ['two open runs', { rows: [row(), row({ run_id: 'r2' })] }, 'has not read the open refresh run'],
  ['a card edited after Pass A started', { cards: [card(C1, { lastUpdated: LATE }), card(C2)] }, 'BLOCK Card 1: it was edited after'],
  ['the article edited after Pass A started', { articles: [article({ lastUpdated: LATE })] }, 'BLOCK Best Velvet: it was edited after'],
  ['a card with no last-edit time', { cards: [card(C1, { lastUpdated: undefined }), card(C2)] }, 'no last-edit time'],
  ['a card of another article', { cards: [card(C1, {}, { 'blog-post': A2 }), card(C2)] }, 'BLOCK Card 1: the card belongs to another article'],
  ["a card that is not one of the run's picks", { rows: [row({ cards: [C2] })] }, "not one of the article's picks"],
  ['a draft card', { cards: [card(C1, { isDraft: true }), card(C2)] }, 'archived or a draft'],
  ['a card with no draft flag', { cards: [card(C1, { isDraft: undefined }), card(C2)] }, 'archived or a draft'],
  ['an archived article', { articles: [article({ isArchived: true })] }, 'archived or a draft'],
  ['an article that lists no cards', { articles: [article({}, { 'best-products': null })] }, 'lists no cards'],
  ['a card the article shows left out and not live', { articles: [article({}, { 'best-products': [C1, C2, A2] })] }, `neither in this call nor read as live: ${A2}`],
] as [string, Opts, string][]) {
  test(`refused: ${name}`, async ($: any, on: any) => {
    const w = world(on, o)
    await readAll($)
    const r: any = await $.tool.call(WHOLE)
    expect(r.deny).toMatch(/^\[mod:refresh-run-guard\] Article publish refused/)
    expect(r.deny).toContain(want)
    expect(((await check($, WHOLE)) as any).decision).toBe('deny')
    expect(w.published).toBe(0)
  })
}

test('refused: never read, read before the last write, or read over 15 minutes ago', async ($: any, on: any) => {
  const w = world(on)
  expect(((await $.tool.call(WHOLE)) as any).deny).toContain('has not read')
  await readAll($)
  await $.tool.call({ tool: CMS, actions: [{ label: 'w', update_collection_items: { collection_id: BPD, request: { items: [{ id: C1, fieldData: { name: 'x' } }] } } }] })
  expect(((await $.tool.call(WHOLE)) as any).deny).toContain('since its last write')
  expect(w.published).toBe(0)
})

test('refused: a query that is not the exact one, or that ran on another Supabase project', async ($: any, on: any) => {
  const w = world(on)
  for (const o of [{ query: `select '${A1}' as webflow_id` }, { project: 'other' }]) {
    await readAll($, o)
    expect(((await $.tool.call(WHOLE)) as any).deny).toContain('has not read the open refresh run')
  }
  // A later read that finds no open run removes the earlier one.
  await readAll($)
  w.opts = { rows: [] }
  await readAll($)
  expect(((await $.tool.call(WHOLE)) as any).deny).toContain('has not read the open refresh run')
  expect(w.published).toBe(0)
})

test('refused: the article before its cards, two articles, the article alone with a card not live', async ($: any, on: any) => {
  const w = world(on)
  await readAll($)
  expect(((await $.tool.call(call(act(BLOG, [A1]), act(BPD, [C1, C2])))) as any).deny).toContain('cards must come before the article')
  expect(((await $.tool.call(call(act(BPD, [C1, C2]), act(BLOG, [A1, A2])))) as any).deny).toContain('more than one article')
  expect(((await $.tool.call(call(act(BLOG, [A1])))) as any).deny).toContain('neither in this call nor read as live')
  expect(w.published).toBe(0)
})

test('refused: anything beside the article and cards, a locale list, a live site publish', async ($: any, on: any) => {
  const w = world(on)
  await readAll($)
  const locale = { label: 'p', publish_collection_items: { collection_id: BLOG, request: { items: [{ id: A1, cmsLocaleIds: ['l'] }] } } }
  const site = { label: 's', publish_site: { site_id: '5e93308a06600f304cd7d4d7', customDomains: ['www.livingcozy.com'] } }
  const write = { label: 'w', update_collection_items: { collection_id: BPD, request: { items: [{ id: C1, fieldData: { name: 'x' } }] } } }
  for (const c of [call(...WHOLE.actions, act(BRANDS, [C1])), call(locale), call(...WHOLE.actions, site), call(write, ...WHOLE.actions), call(site)]) {
    expect(((await $.tool.call(c)) as any).deny).toBeDefined()
    expect(((await check($, c)) as any).decision).toBe('deny')
  }
  expect(w.published).toBe(0)
})

test('the pure parts: shape, the exact query, ages', () => {
  expect(articlePublishItems(WHOLE)).toEqual([{ collection: BPD, id: C1 }, { collection: BPD, id: C2 }, { collection: BLOG, id: A1 }])
  const q = (query: string, project_id: any = PROJECT) => runSqlId({ query, project_id })
  expect(q(runSql(A1))).toBe(A1)
  expect(q(`${runSql(A1)};`)).toBe(A1)
  expect(q(runSql(A1).replace(')', ') '))).toBe(A1)
  expect(runSqlId({ query: runSql(A1) })).toBeNull()
  expect(q(runSql(A1).replace("= 'review_publish'", "= 'x'"))).toBeNull()
  expect(q(`${runSql(A1)} or true`)).toBeNull()
  expect(runSqlId({ query: runSql(A1), project_id: PROJECT, input: { query: 'select 1' } })).toBeNull()
  const at = NOW - 900_000
  const seen: any = { [C1]: { collection: BPD, name: 'c', blogPost: A1, cards: [], lastUpdated: EDITED, lastPublished: '', isArchived: false, isDraft: false, readAt: at } }
  const items = [{ collection: BPD, id: C1 }]
  const judge = (s: any, runAt: number, now: number) => judgeArticle(items, s, { [A1]: { row: row(), readAt: runAt } }, now).receipts[0]
  expect(judge(seen, at, NOW).verdict).toBe('PASS')
  expect(judge(seen, NOW, NOW + 1).reason).toContain('read from Webflow over 15 minutes ago')
  expect(judge({ [C1]: { ...seen[C1], readAt: NOW } }, at, NOW + 1).reason).toContain('refresh run was read over 15 minutes ago')
  expect(judge({ [C1]: { ...seen[C1], collection: BLOG } }, at, NOW).reason).toContain('another collection')
  expect(judgeArticle([], {}, {}, NOW).receipts).toEqual([])
  expect(articleAsk(items, judgeArticle(items, seen, { [A1]: { row: row(), readAt: at } }, NOW))).toContain('Publish 1 card of velvet-sofa')
})
