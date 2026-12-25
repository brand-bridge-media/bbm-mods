// Why (LCH-600): ordinary changes (a 7-row data fix, a picture swap) were taking over an hour to reach
// production, and every session re-discovered "it's the queue" from scratch. This mod puts a clock on every
// PR a session opens, wakes the session when the clock passes its budget, and records the diagnosis as one
// occurrence comment so the incidents add up to evidence about WHICH stage eats the time.
// LC-2141 (2026-12-20, bbm-work #2889): Jira is read-only since 2026-12-13, so occurrences are GitHub issue comments.
// Decisions live here (pure, tested); ./register.ts gathers facts through the session's MCP servers and acts.

export const OWN = '[mod:slowness-report]'
// LC-2141: the occurrence log. LC-2484's GitHub twin (bbm-work #39) was retired as a track epic and LCH-618 / LCH-697
// were never copied (closed in Jira), so no cause owner was open. One open ci-speed issue collects every occurrence;
// the stage on each comment's first line keeps the per-cause count. A fix story the track opens takes over a stage
// by being named in CAUSE_TICKETS or in the report's cause_ticket.
export const LOG = 'brand-bridge-media/bbm-work#2893'
const ORG = 'brand-bridge-media'

const MIN = 60_000
/** A small change should be live inside this. A target, not today's median (37 min green-to-merged on 2026-11-05). */
export const BUDGET_MS = 30 * MIN
/** One wake per PR, at the budget. One PR is one occurrence: a second report would double-count the cause. */
export const WAKE_AT_MS = [BUDGET_MS] as const
export const POLL_MS = 3 * MIN
export const MAX_ERRORS = 5

// Operator decision (2026-11-05, LCH-600): an incident is never its own ticket. It is recorded as one dated
// occurrence comment, with references, on the ticket that owns its CAUSE, so recurrence piles up where the
// architectural fix lives and the comment count per cause ticket is the recurrence measure. This table is the
// only place a stage maps to a cause ticket; a cause with no ticket yet goes to the epic itself.
// LCH-720 (2026-11-17): LCH-603, LCH-614 and LCH-595 closed on 11-15/16 but kept receiving occurrences, so the stories
// that now own those causes never saw their recurrence. Re-pointed at the open owners; routeOccurrence() below sends a
// report to the epic whenever an owner turns out to be closed, so a stale entry can never hide an occurrence again.
// LC-2141: every stage goes to the log until the ci-speed track names an open fix story for it.
export const CAUSE_TICKETS = {
  runner_queue: LOG,   // jobs waiting for a free check runner (was LCH-618, closed in Jira, never copied)
  train_wait: LOG,     // green, waiting for the merge queue (Trunk) to form or tick (was LCH-697)
  train_recheck: LOG,  // the queue re-running checks or rejecting a batch member (was LCH-697)
  reviewer: LOG,       // AI reviewer slow, timed out or red
  failed_check: LOG,   // a red check, eviction or retry round
  deploy: LOG,         // merged, waiting on the deploy
  human: LOG,          // waiting on a person
  other: LOG,
} as const
export type Stage = keyof typeof CAUSE_TICKETS
export const STAGES = Object.keys(CAUSE_TICKETS) as Stage[]

export type { Clock } from '../types'
import type { Clock } from '../types'

export type CheckRun = { name: string; status: string; conclusion: string | null }
export type PrFacts = { state: string; merged: boolean; mergedAt?: number; title?: string; autoMerge?: boolean; mergeableState?: string }
export type Observation = { kind: 'pr'; pr: PrFacts; runs?: CheckRun[] } | { kind: 'error' }

export const clockKey = (c: Pick<Clock, 'owner' | 'repo' | 'number'>) => `${c.owner}/${c.repo}#${c.number}`

function json(text: string): unknown {
  try { return JSON.parse(text) } catch { return undefined }
}

export function prNumberFrom(text: string): number | undefined {
  const v = json(text) as any
  if (v && typeof v === 'object' && Number.isInteger(v.number)) return v.number
  const all = [...text.matchAll(/\/pull\/(\d+)/g)]
  return all.length ? Number(all[all.length - 1]![1]) : undefined
}

/** The clock's server when a session has no GitHub connector (bbm-work#3159): the `gh` command. */
export const GH = 'gh'

/**
 * When a PR the session just subscribed to was opened, if that is a fresh, open PR (bbm-work#3159). Project threads open
 * PRs with `gh api`, where no tool call carries the number, but every session subscribes to the PR it opened, and that
 * call names it. Reading the number out of a shell command's output was tried first and guessed wrong too easily.
 * A PR older than one budget was opened elsewhere: watching it is not opening it, so it gets no clock.
 */
export function freshlyOpened(text: string, now: number): number | undefined {
  const v = json(text) as any
  if (parsePr(text)?.state !== 'open' || typeof v.created_at !== 'string') return undefined
  const at = Date.parse(v.created_at)
  return now - at < BUDGET_MS ? at : undefined // an unreadable date is NaN, which is never below the budget
}

/** pull_request_read `get` text -> the facts a stall needs. Undefined when unreadable. */
export function parsePr(text: string): PrFacts | undefined {
  const v = json(text) as any
  // Only a state GitHub actually uses counts as read; anything else goes down the error path.
  if (!v || typeof v !== 'object' || !['open', 'closed'].includes(String(v.state).toLowerCase())) return undefined
  const mergedAt = typeof v.merged_at === 'string' ? Date.parse(v.merged_at) : NaN
  return {
    state: v.state.toLowerCase(),
    // An empty or unparseable merged_at is not a merge: only merged:true or a real timestamp ends the clock.
    merged: v.merged === true || Number.isFinite(mergedAt),
    ...(Number.isFinite(mergedAt) ? { mergedAt } : {}),
    ...(typeof v.title === 'string' ? { title: v.title } : {}),
    ...(v.auto_merge !== undefined ? { autoMerge: !!v.auto_merge } : {}),
    ...(typeof v.mergeable_state === 'string' ? { mergeableState: v.mergeable_state } : {}),
  }
}

export function parseCheckRuns(text: string): CheckRun[] | undefined {
  const v = json(text)
  const list = Array.isArray(v) ? v : (v && typeof v === 'object' ? (v as { check_runs?: unknown }).check_runs : undefined)
  if (!Array.isArray(list)) return undefined
  return list.filter((r: any) => r && typeof r.name === 'string' && typeof r.status === 'string')
    .map((r: any) => ({ name: r.name, status: r.status.toLowerCase(), conclusion: typeof r.conclusion === 'string' ? r.conclusion.toLowerCase() : null }))
}

/** One line a person can read: how many checks are waiting for a runner, running, failed, done. */
export function summariseRuns(runs: CheckRun[] | undefined): string {
  if (!runs) return 'check runs: NOT CHECKED (unreadable)'
  if (runs.length === 0) return 'check runs: none registered'
  const queued = runs.filter(r => r.status === 'queued' || r.status === 'waiting' || r.status === 'pending')
  const running = runs.filter(r => r.status === 'in_progress')
  const failed = runs.filter(r => r.status === 'completed' && ['failure', 'timed_out', 'cancelled', 'action_required'].includes(r.conclusion ?? ''))
  const names = (l: CheckRun[]) => l.slice(0, 6).map(r => r.name).join(', ') + (l.length > 6 ? `, +${l.length - 6}` : '')
  const parts = [`${runs.length} checks`, `${queued.length} queued${queued.length ? ` (${names(queued)})` : ''}`,
    `${running.length} running${running.length ? ` (${names(running)})` : ''}`, `${failed.length} failed${failed.length ? ` (${names(failed)})` : ''}`]
  return `check runs: ${parts.join('; ')}`
}

const mins = (ms: number) => Math.round(ms / MIN)
const iso = (t: number) => new Date(t).toISOString().slice(0, 16) + 'Z'

export type Decision = { done: boolean; wake?: string; patch?: Partial<Clock> }

/** What one poll means for one clock. Merged/closed ends it quietly; a crossed threshold wakes the session. */
export function decide(c: Clock, o: Observation, now: number): Decision {
  if (o.kind === 'error') {
    const errors = (c.errors ?? 0) + 1
    return errors >= MAX_ERRORS ? { done: true } : { done: false, patch: { errors } }
  }
  if (o.pr.merged || o.pr.state === 'closed') return { done: true }
  const due = WAKE_AT_MS[c.nextWake]
  const elapsed = now - c.startedAt
  if (due === undefined || elapsed < due) return { done: false, patch: { errors: 0 } }
  return { done: false, patch: { errors: 0, nextWake: c.nextWake + 1 }, wake: wakeText(c, o, now) }
}

export function wakeText(c: Clock, o: Extract<Observation, { kind: 'pr' }>, now: number): string {
  const key = clockKey(c)
  const facts = [
    `opened ${iso(c.startedAt)}, ${mins(now - c.startedAt)} min ago (budget ${mins(BUDGET_MS)} min); not merged`,
    `auto-merge ${o.pr.autoMerge === undefined ? 'NOT CHECKED' : o.pr.autoMerge ? 'on' : 'OFF'}`,
    o.pr.mergeableState ? `mergeable_state ${o.pr.mergeableState}` : '',
    summariseRuns(o.runs),
  ].filter(Boolean).join('; ')
  return `${OWN} ${key} is over its time budget: ${facts}. ` +
    `Find where the time went (${STAGES.join(' / ')}): read the PR's check runs (queued vs started times), its merge-train status and comment, ` +
    `and .github/MERGE-TRAIN.md. Measure; do not guess. Then call mcp__slowness-report__report once with pr "${key}", the stage, the cause, ` +
    `the evidence (run ids, check names, minutes) and the fix. It records ONE occurrence comment on the ticket that owns that cause ` +
    `(never a new ticket). Keep moving the change itself too: a data fix can be applied as data now (CLAUDE.md section 3).`
}

export type Report = {
  subject: string
  stage: Stage
  cause: string
  evidence: string
  fix: string
  pr?: string
  startedAt?: number
  waitedMinutes?: number
  stillWaiting?: boolean
  /** An existing GitHub issue that owns this cause better than the default table, as `owner/repo#N` (LC-2141). */
  causeTicket?: string
  source: 'auto' | 'operator' | 'session'
}

/** Checks the model's report call. Returns the report or the reason it was refused. */
export function readReport(a: Record<string, unknown>, source: Report['source']): Report | string {
  const s = (k: string) => (typeof a[k] === 'string' ? (a[k] as string).trim() : '')
  const missing = ['subject', 'stage', 'cause', 'evidence', 'fix'].filter(k => !s(k))
  if (missing.length) return `${OWN} missing ${missing.join(', ')}. Every occurrence needs what was being changed, the stage, the cause, the evidence and the fix.`
  const stage = s('stage') as Stage
  if (!STAGES.includes(stage)) return `${OWN} stage must be one of ${STAGES.join(', ')}.`
  const ref = s('cause_ticket') ? issueRef(s('cause_ticket')) : undefined
  if (s('cause_ticket') && !ref) return `${OWN} cause_ticket must be an existing GitHub issue, e.g. brand-bridge-media/bbm-work#2893 or WORK-2893 (Jira keys are read-only since 2026-12-13).`
  const ticket = ref ? refKey(ref) : ''
  const started = s('started_at') ? Date.parse(s('started_at')) : NaN
  const waited = Number(a.waited_minutes)
  return {
    subject: s('subject'), stage, cause: s('cause'), evidence: s('evidence'), fix: s('fix'),
    ...(s('pr') ? { pr: s('pr') } : {}),
    ...(Number.isFinite(started) ? { startedAt: started } : {}),
    ...(Number.isFinite(waited) && waited > 0 ? { waitedMinutes: Math.round(waited) } : {}),
    ...(a.still_waiting === true ? { stillWaiting: true } : {}),
    ...(ticket ? { causeTicket: ticket } : {}),
    source,
  }
}

/** Accepts `owner/repo#N`, `#N` or `N` (the last two need a default repo) -> a clock key. */
export function normalisePr(pr: string | undefined, defaultRepo?: { owner: string; repo: string }): string | undefined {
  if (!pr) return undefined
  const full = /^([\w.-]+)\/([\w.-]+)#(\d+)$/.exec(pr.trim())
  if (full) return `${full[1]}/${full[2]}#${full[3]}`
  const url = /github\.com\/([\w.-]+)\/([\w.-]+)\/pull\/(\d+)/.exec(pr)
  if (url) return `${url[1]}/${url[2]}#${url[3]}`
  const n = /^#?(\d+)$/.exec(pr.trim())
  return n && defaultRepo ? `${defaultRepo.owner}/${defaultRepo.repo}#${n[1]}` : undefined
}

/** The measured clock wins over the model's numbers; the model's numbers fill in when no clock ran. */
export function timing(r: Report, clock: Clock | undefined, now: number): { startedAt?: number; waited?: number; measured: boolean } {
  if (clock) return { startedAt: clock.startedAt, waited: mins(now - clock.startedAt), measured: true }
  if (r.startedAt !== undefined) return { startedAt: r.startedAt, waited: mins(now - r.startedAt), measured: false }
  return { waited: r.waitedMinutes, measured: false }
}

/** Where this occurrence is recorded: the session's named cause ticket, else the table's owner for the stage. */
export function causeTicketFor(r: Report): string {
  return r.causeTicket ?? CAUSE_TICKETS[r.stage]
}

export type Route = { ticket: string; note?: string }

/**
 * LCH-720: where the occurrence is actually written, given the owner issue's state ('open' / 'closed'; undefined =
 * could not read it). A closed owner sends it to the log with a note naming the closed issue, so the occurrence stays
 * where someone reads it and the stale table entry is visible. An unreadable state keeps the owner (fail open: a
 * GitHub hiccup must not move every report) and says the state was NOT CHECKED.
 */
export function routeOccurrence(owner: string, state: string | undefined): Route {
  if (owner === LOG) return { ticket: LOG }
  if (state === undefined) return { ticket: owner, note: `owner state NOT CHECKED (GitHub issue unreadable)` }
  if (state.toLowerCase() === 'closed') {
    return { ticket: LOG, note: `cause owner ${owner} is closed, so this was recorded on ${LOG} instead; point CAUSE_TICKETS (claude-mods/slowness-report/hooks/logic.ts) or cause_ticket at an open issue (LCH-720)` }
  }
  return { ticket: owner }
}

/** GitHub MCP issue_read `get` text -> 'open' / 'closed', or undefined when it cannot be read. */
export function issueStateFrom(text: string | undefined): string | undefined {
  const v = text === undefined ? undefined : json(text) as any
  const state = typeof v?.state === 'string' ? v.state.toLowerCase() : ''
  return state === 'open' || state === 'closed' ? state : undefined
}

export type IssueRef = { owner: string; repo: string; number: number }

// LC-2141: the stand-in keys the Jira-to-GitHub copy uses for issues born in GitHub.
const STAND_IN: Record<string, string> = { WORK: 'bbm-work', HEALTH: 'bbm-health-issues', CONTENT: 'bbm-content' }

/**
 * A cause owner -> the GitHub issue it names. Accepts `owner/repo#N`, `repo#N` (in the org), an issue URL, or a
 * stand-in key (WORK-n, HEALTH-n, CONTENT-n). A Jira key (LC-2076) is not an address: Jira is read-only.
 */
export function issueRef(ref: string): IssueRef | undefined {
  const t = ref.trim()
  const url = /^https?:\/\/(?:www\.)?github\.com\/([\w.-]+)\/([\w.-]+)\/issues\/(\d+)(?:[/?#].*)?$/.exec(t)
  if (url) return { owner: url[1]!, repo: url[2]!, number: Number(url[3]) }
  const full = /^(?:([\w.-]+)\/)?([\w.-]+)#(\d+)$/.exec(t)
  if (full) return { owner: full[1] ?? ORG, repo: full[2]!, number: Number(full[3]) }
  const key = /^(WORK|HEALTH|CONTENT)-(\d+)$/i.exec(t)
  if (key) return { owner: ORG, repo: STAND_IN[key[1]!.toUpperCase()]!, number: Number(key[2]) }
  return undefined
}

export const refKey = (r: IssueRef) => `${r.owner}/${r.repo}#${r.number}`
export const issueUrl = (r: IssueRef) => `https://github.com/${r.owner}/${r.repo}/issues/${r.number}`

/** One occurrence, as one comment. Its first line is fixed-format so occurrences can be counted and grepped. */
export function occurrenceBody(r: Report, t: ReturnType<typeof timing>, now: number, routeNote?: string): string {
  const by = r.source === 'auto' ? 'auto: PR passed its time budget' : r.source === 'operator' ? 'operator ran /slow' : 'session report'
  return [
    `SLOWNESS OCCURRENCE ${iso(now)} | stage ${r.stage} | waited ${t.waited !== undefined ? `${t.waited} min` : 'NOT CHECKED'} (budget ${mins(BUDGET_MS)}) | ${r.pr ?? 'no PR'} | ${by}`,
    '',
    `- Change: ${r.subject}`,
    `- Clock: started ${t.startedAt !== undefined ? iso(t.startedAt) : 'NOT CHECKED'}${t.measured ? ' (measured from PR creation)' : ' (as reported)'}; still waiting: ${r.stillWaiting ? 'yes' : 'no / not stated'}`,
    `- Cause: ${r.cause}`,
    `- Evidence: ${r.evidence}`,
    `- Fix / note: ${r.fix}`,
    ...(routeNote ? [`- Routing: ${routeNote}`] : []),
    '',
    `Recorded by the slowness-report mod (log ${LOG}). One comment per occurrence; the count of these comments is this cause's recurrence.`,
  ].join('\n')
}

/** What /slow asks the session to do. */
export function operatorAsk(args: string): string {
  const what = args.trim() || '(not described: work out from this session what is waiting)'
  return `${OWN} The operator ran /slow: something in this session is taking too long. They said: "${what}". ` +
    `Find what is waiting and measure where the time went (runner queue / checks running / merge train / failed check & retry / deploy / review / human), ` +
    `from check runs, merge-train status and workflow runs, not from memory. Then call mcp__slowness-report__report (source is recorded as the operator) ` +
    `with the PR if there is one; it records one occurrence on the ticket that owns the cause (never a new ticket). ` +
    `Tell the operator in plain words what is stuck, why, and which cause ticket it was recorded on. ` +
    `Then keep the actual change moving.`
}
