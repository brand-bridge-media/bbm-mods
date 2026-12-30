// Rule 9 (bbm-work#3322): may a refresh run's article and its own cards go live from a session?
//
// Why it exists: the operator asked (2026-12-29) for the refresh to publish the page it was told to publish, instead of
// handing over a list of items to click. Until then every article publish was refused, whatever had been approved.
// All of this must hold, and anything that could not be read is NOT CHECKED, which refuses:
//  1. every action publishes plain item ids in Blog Posts or Best Products Data (articlePublishItems in register.ts);
//  2. the items are ONE article and cards that belong to it, the cards before the article, and every card the article
//     shows is either in the call or already live as staged;
//  3. the article has exactly one open refresh run, and that run's NEWEST review_publish decision is the operator's
//     publish yes;
//  4. that run's Pass A is a full PASS under 24 hours old which STARTED after the last edit of every item;
//  5. no item is a draft or archived;
//  6. the operator presses Allow on the engine's permission prompt. The recorded yes in (3) is written by a session, so
//     it cannot be the only yes; the prompt also names what was edited after it. (Same as rule 8, bbm-work#3175.)
// The evidence is what this session read through the real tools (LC-1017: a hook has no credentials). Rule 1 stops a
// session from writing the Pass A receipt itself.
// Known limits: an edit by ANOTHER session after the reads (15 minutes at most) is not seen, nor is one made while the
// prompt waits. Pass B after the publish is the check for both.
// Review by 2027-03-29: if no article was published through this rule by then, remove it.

import type { ArticleSeen, CatalogCtx } from '../types'

export const BLOG_POSTS = '65fa33419d90d967c68a0964'
export const BEST_PRODUCTS = '66148a432b8b6c7bed3c0eb7'
const READ_MAX_AGE = 15 * 60 * 1000
const AUDIT_MAX_AGE = 24 * 60 * 60 * 1000

export type ArticleReceipt = { id: string; name: string; verdict: 'PASS' | 'BLOCK' | 'NOT CHECKED'; reason: string }
export type ArticleJudgement = {
  receipts: ArticleReceipt[]
  articleId: string
  slug: string
  /** ms epoch of the recorded yes */
  yesAt: number
  /** names of the items edited after that yes */
  editedSinceYes: string[]
}
type Item = { collection: string; id: string }

// The ONE Supabase read the rule trusts, matched exactly with only the article's Webflow id varying. A row per OPEN run.
export const RUN_SQL_HEAD =
  'select r.webflow_item_id as webflow_id, r.id as run_id, r.article_slug, r.status, ' +
  "(select jsonb_build_object('verdict', q.a->'verdict', 'scope', q.a->'scope', 'counts', q.a->'counts', 'started_at', q.a->'started_at') " +
  "from (select r.selection_provenance->'technical_audit'->'pass_a' as a) q) as pass_a, " +
  'd.status as decision_status, d.answer as decision_answer, d.answered_by, ' +
  '(extract(epoch from d.answered_at)*1000)::bigint as answered_ms, ' +
  '(select json_agg(s.webflow_item_id) from roundup_slots s where s.blog_post_webflow_id = r.webflow_item_id) as cards ' +
  'from refresh_runs r left join lateral (select * from refresh_decisions x where x.run_id = r.id ' +
  "and x.card = 'review_publish' order by x.asked_at desc limit 1) d on true " +
  "where r.status not in ('done', 'abandoned') and r.webflow_item_id in ("

export const runSql = (articleId: string): string => `${RUN_SQL_HEAD}'${articleId}')`

const time = (v: unknown): number => (typeof v === 'string' ? Date.parse(v) : NaN)
const list = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])
const fresh = (at: number, now: number): boolean => now - at >= 0 && now - at <= READ_MAX_AGE

/** Is the item live exactly as staged? */
const live = (s: ArticleSeen): boolean =>
  !s.isArchived && !s.isDraft && time(s.lastPublished) >= time(s.lastUpdated)

/** The conditions on the run itself: null when they all hold, else the first that does not. */
function runProblem(row: Record<string, any>, now: number): [ArticleReceipt['verdict'], string] | null {
  if (typeof row.status !== 'string' || ['done', 'abandoned'].includes(row.status)) return ['BLOCK', 'the refresh run is not open']
  const answer = row.decision_answer
  if (!row.decision_status) return ['BLOCK', "the run has no publish decision, so the operator's yes is missing"]
  if (row.decision_status !== 'answered') return ['BLOCK', `the run's newest publish decision is ${row.decision_status}, not answered, so the operator's yes is missing`]
  if (!answer || typeof answer !== 'object' || answer.publish !== true) return ['BLOCK', "the operator's newest answer is not a yes to publish"]
  if (list(answer.remake).length || answer.keep_staged === true) return ['BLOCK', "the operator's newest answer asks for changes or to keep the page staged"]
  if (!/^operator\b/i.test(String(row.answered_by ?? ''))) return ['BLOCK', 'the publish decision was not answered by the operator']
  if (!(Number(row.answered_ms) > 0)) return ['NOT CHECKED', 'the publish decision has no answer time']
  const a = row.pass_a
  if (!a || typeof a !== 'object' || !a.verdict) return ['BLOCK', 'the run has no Pass A receipt']
  if (a.verdict !== 'PASS' || a.counts?.blocking !== 0) return ['BLOCK', `the run's Pass A is ${a.verdict === 'PASS' ? 'a PASS with blocking findings' : a.verdict}, not a PASS`]
  if (a.scope !== 'full' || a.counts?.not_checked !== 0) return ['NOT CHECKED', "the run's Pass A did not check everything (it needs scope full and nothing left unchecked)"]
  const started = time(a.started_at)
  if (!Number.isFinite(started)) return ['NOT CHECKED', "the run's Pass A does not say when it started; run it again"]
  if (!(now - started >= 0 && now - started <= AUDIT_MAX_AGE)) return ['BLOCK', "the run's Pass A is over 24 hours old"]
  return null
}

/** One receipt per item, in order. The publish goes on only when there is at least one and every one is PASS. */
export function judgeArticle(items: Item[], seen: Record<string, ArticleSeen>, runs: Record<string, CatalogCtx>, now: number): ArticleJudgement {
  const articles = items.filter(i => i.collection === BLOG_POSTS)
  const cardOf = (i: Item): string => seen[i.id]?.blogPost ?? ''
  const articleId = articles[0]?.id ?? items.map(cardOf).find(Boolean) ?? ''
  const run = runs[articleId]
  const row = (run?.row ?? {}) as Record<string, any>
  const yesAt = Number(row.answered_ms)
  const editedSinceYes: string[] = []

  let whole: [ArticleReceipt['verdict'], string] | null = null
  if (articles.length > 1) whole = ['BLOCK', 'the call publishes more than one article']
  else if (articles.length && items[items.length - 1].collection !== BLOG_POSTS) whole = ['BLOCK', 'the cards must come before the article']
  else if (!articleId) whole = ['NOT CHECKED', "this session has not read the items from Webflow since its last write, so the article they belong to is unknown"]
  else if (!run) whole = ['NOT CHECKED', 'this session has not read the open refresh run of this article (none, or more than one, also reads this way)']
  else if (!fresh(run.readAt, now)) whole = ['NOT CHECKED', 'the refresh run was read over 15 minutes ago']
  else whole = runProblem(row, now)

  const started = time(row.pass_a?.started_at)
  const own = list(row.cards)
  const judgeOne = (i: Item): [ArticleReceipt['verdict'], string] => {
    const s = seen[i.id]
    if (!s) return ['NOT CHECKED', 'this session has not read it from Webflow since its last write']
    if (s.collection !== i.collection) return ['NOT CHECKED', 'it was read from another collection']
    if (!fresh(s.readAt, now)) return ['NOT CHECKED', 'it was read from Webflow over 15 minutes ago']
    if (i.collection === BEST_PRODUCTS && s.blogPost !== articleId) return ['BLOCK', 'the card belongs to another article']
    if (whole) return whole
    if (i.collection === BEST_PRODUCTS && !own.includes(i.id)) return ['BLOCK', "the card is not one of the article's picks"]
    if (s.isArchived || s.isDraft) return ['BLOCK', 'it is archived or a draft']
    const edited = time(s.lastUpdated)
    if (!Number.isFinite(edited)) return ['NOT CHECKED', 'Webflow gave no last-edit time']
    if (edited >= started) return ['BLOCK', "it was edited after the run's Pass A started, so that check is out of date"]
    if (edited > yesAt) editedSinceYes.push(s.name || i.id)
    if (i.collection === BLOG_POSTS) {
      if (!s.cards.length) return ['NOT CHECKED', 'the article lists no cards']
      const inCall = new Set(items.map(x => x.id))
      const missing = s.cards.filter(c => !inCall.has(c) && !(seen[c] && fresh(seen[c].readAt, now) && live(seen[c])))
      if (missing.length) return ['BLOCK', `cards it shows are neither in this call nor read as live: ${missing.join(', ')}`]
    }
    return ['PASS', "approved by the operator; the run's Pass A passed after its last edit"]
  }
  const receipts = items.map(i => {
    const [verdict, reason] = judgeOne(i)
    return { id: i.id, name: seen[i.id]?.name ?? '', verdict, reason }
  })
  return { receipts, articleId, slug: String(row.article_slug ?? ''), yesAt, editedSinceYes }
}

export const articleAllowed = (j: ArticleJudgement): boolean => j.receipts.length > 0 && j.receipts.every(r => r.verdict === 'PASS')

export const describeArticle = (rs: ArticleReceipt[]): string =>
  rs.map(r => `${r.verdict} ${r.name || r.id}: ${r.reason}`).join(' | ')

export const articleNext = (articleId: string): string =>
  "To publish a refresh run's article: finish every Webflow write; run run-article-audit.yml with the run_id and write_receipt, and wait for PASS; " +
  "have the operator's yes on the run's review_publish decision; then read every card and the article with list_collection_items " +
  '(one action per collection, filter by id, no locale) and run this exact query: ' +
  `${runSql(articleId || '<article webflow id>')} ` +
  'Then send publish_collection_items as a call of its own with plain item ids, the Best Products Data action first and the Blog Posts action last. ' +
  'The operator is then asked to allow it. A live site publish stays a human click.'

/** What the operator reads on the permission prompt. */
export function articleAsk(items: Item[], j: ArticleJudgement): string {
  const cards = items.filter(i => i.collection === BEST_PRODUCTS).length
  const what = [cards ? `${cards} card${cards === 1 ? '' : 's'}` : '', cards < items.length ? 'the article' : ''].filter(Boolean).join(' and ')
  const edits = j.editedSinceYes.length ? `EDITED SINCE THAT YES: ${j.editedSinceYes.join(', ')}.` : 'Nothing was edited since that yes.'
  return `Publish ${what} of ${j.slug} to livingcozy.com? Your yes was recorded ${new Date(j.yesAt).toISOString().slice(0, 16).replace('T', ' ')} UTC. ` +
    `${edits} The pre-publish check passed after the last edit.`
}
