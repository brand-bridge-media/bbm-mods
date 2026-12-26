// Rule 8 (bbm-work#3175): may these hands-on reviews go live from a session?
//
// Why it exists: once every live publish was guarded (bbm-work#3158) a review had no way out at all, because the only
// audit the guard knew was the articles' Pass A, which refuses reviews by name. Reviews have their own audit,
// run-review-audit.yml. Two things are needed, and neither can be typed by a session:
//  1. a passing STAGING audit of each review that started after its last edit. The guard asks GitHub for the audit's
//     runs itself. A run's name carries its target and its slugs, and the audit is green only when every review in it
//     passed, so the run's name and result are the receipt.
//  2. the operator's yes, taken by the engine's own permission prompt at the moment of the publish. A hook's ask is
//     answered by a person: no classifier or saved rule settles it, and where nobody can be asked it is a refusal.
// What the session supplies is only which item has which slug and when it was last edited, as Webflow answered it.
// Known limit: an edit made by ANOTHER session after that read is not seen here. The live audit after the publish is.
// Review by 2027-03-26: if no review was published through this rule by then, remove it.

import type { ReviewSeen } from '../types'

export const REVIEWS_COLLECTION = '65fa33419d90d967c68a0961'
const HOUR = 60 * 60 * 1000
const READ_MAX_AGE = HOUR
const AUDIT_MAX_AGE = 24 * HOUR
const SLUG = /^[a-z0-9][a-z0-9-]*$/

export type AuditRun = { title: string; branch: string; event: string; status: string; conclusion: string | null; started: string; url: string }
export type ReviewReceipt = { id: string; slug: string; verdict: 'PASS' | 'BLOCK' | 'NOT CHECKED'; reason: string; url?: string }

export const AUDIT_RUNS_ARGV = [
  'gh', 'api',
  'repos/brand-bridge-media/bbm-infrastructure/actions/workflows/run-review-audit.yml/runs?branch=main&event=workflow_dispatch&per_page=50',
  '--jq',
  '[.workflow_runs[] | {title: .display_title, branch: .head_branch, event, status, conclusion, started: .run_started_at, url: .html_url}]',
]

/** The audit's runs, or null when GitHub could not be read (the caller then refuses). */
export function parseRuns(r: { exitCode?: number; stdout?: unknown } | undefined): AuditRun[] | null {
  if (!r || r.exitCode !== 0) return null
  try {
    const v = JSON.parse(String(r.stdout ?? ''))
    return Array.isArray(v) ? (v.filter(x => x && typeof x === 'object') as AuditRun[]) : null
  } catch {
    return null
  }
}

/** The slugs a STAGING audit run on main covered, from its name. The closing bracket proves the name was not cut short. */
export function auditedSlugs(run: AuditRun): string[] {
  if (run.branch !== 'main' || run.event !== 'workflow_dispatch') return []
  const m = /^Review audit staging \[([^\[\]]+)\]$/.exec(String(run.title ?? ''))
  return m ? m[1].split(',').map(s => s.trim()) : []
}

function judgeOne(id: string, s: ReviewSeen | undefined, runs: AuditRun[] | null, now: number): ReviewReceipt {
  const out = (verdict: ReviewReceipt['verdict'], reason: string, url?: string): ReviewReceipt => ({ id, slug: s?.slug ?? '', verdict, reason, url })
  if (!s) return out('NOT CHECKED', 'this session has not read the review from Webflow since its last write')
  if (!(now - s.readAt >= 0 && now - s.readAt <= READ_MAX_AGE)) return out('NOT CHECKED', 'the Webflow read is over 60 minutes old')
  if (!SLUG.test(s.slug)) return out('NOT CHECKED', 'the Webflow read has no usable slug')
  if (s.isArchived || s.isDraft) return out('BLOCK', 'the review is archived or a draft')
  const edited = Date.parse(s.lastUpdated)
  if (!Number.isFinite(edited)) return out('NOT CHECKED', 'the Webflow read has no last-edit time')
  if (!runs) return out('NOT CHECKED', "the audit's runs could not be read from GitHub")
  // The NEWEST audit decides, so a pass never outlives a later block.
  const run = runs
    .filter(r => auditedSlugs(r).includes(s.slug) && Number.isFinite(Date.parse(r.started)))
    .sort((a, b) => Date.parse(b.started) - Date.parse(a.started))[0]
  if (!run) return out('BLOCK', 'no staging audit names this review')
  const started = Date.parse(run.started)
  if (run.status !== 'completed') return out('NOT CHECKED', 'its newest staging audit has not finished', run.url)
  if (run.conclusion !== 'success') return out('BLOCK', 'its newest staging audit did not pass', run.url)
  if (started < edited) return out('BLOCK', 'it was edited after its newest staging audit started', run.url)
  if (now - started > AUDIT_MAX_AGE) return out('BLOCK', 'its newest staging audit is over 24 hours old', run.url)
  return out('PASS', 'staging audit passed after the last edit', run.url)
}

/** One receipt per item, in order. */
export function judgeReviews(ids: string[], seen: Record<string, ReviewSeen>, runs: AuditRun[] | null, now: number): ReviewReceipt[] {
  return ids.map(id => judgeOne(id, seen[id], runs, now))
}

export const describeReviews = (rs: ReviewReceipt[]): string =>
  rs.map(r => `${r.verdict} ${r.slug || r.id}: ${r.reason}${r.url ? ` (${r.url})` : ''}`).join(' | ')

export const REVIEW_NEXT =
  'To publish reviews: finish every Webflow write; run run-review-audit.yml on main with target staging and wait for green; ' +
  'read each review with list_collection_items (one action, no locale); then send publish_collection_items on the Reviews ' +
  'collection as a call of its own, with plain item ids. The operator is then asked to allow it, and Allow is their yes: do not also ask in chat.'

/** What the operator reads on the permission prompt. */
export function reviewAsk(ids: string[], seen: Record<string, ReviewSeen>): string {
  const names = ids.map(id => seen[id]?.slug || id)
  return `Publish ${names.length} review${names.length === 1 ? '' : 's'} to livingcozy.com? ${names.join(', ')}. ` +
    'Each passed its staging audit after its last edit. Allow is your yes to publish.'
}
