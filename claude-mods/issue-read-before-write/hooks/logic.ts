// Which GitHub issue writes are refused, and which calls count as reading an issue's comments (LC-2141).
//
// Why: an issue's title, labels and open/closed state go stale; only its NEWEST comment says where the work
// stands. LC-1345 was twice reported live from its title while its newest comment recorded it dormant
// (LC-1496). The rule lived in jira-read-before-write while the trackers were in Jira; the trackers moved to
// GitHub Issues on 2026-12-13, so the operator chose (audit card, 2026-12-20) to port it here.
// Review this reason by 2027-03-20: if sessions read comments by habit and the shadow notes stay at zero,
// fold or cut the mod.
//
// Scope: the four tracker repos only. A comment on a pull request or on another repo's issue is not a
// tracker write and passes untouched.

export const OWNER = 'brand-bridge-media'
export const TRACKERS = ['bbm-work', 'bbm-health-issues', 'bbm', 'bbm-content']

// Logs before it blocks (operating value 1): through SHADOW_UNTIL (inclusive, UTC) a refusal is a note and
// a toast and the call runs; from the day after, it is refused.
export const SHADOW_UNTIL = '2027-01-03'

const OWN = '[mod:issue-read-before-write]'

/** GitHub MCP servers (the connector and a custom server): any tool, the leaf name decides. */
export const GITHUB_MCP = /^mcp__(github|GitHub\w*)__\w+$/i

export type Verdict =
  | { kind: 'allow' }
  | { kind: 'deny'; text: string }

function isTracker(owner: string, repo: string): boolean {
  return owner.toLowerCase() === OWNER && TRACKERS.includes(repo.toLowerCase())
}

function ref(repo: string, n: string | number): string {
  return `${repo.toLowerCase()}#${String(n).replace(/^#/, '')}`
}

function leafOf(tool: string): string {
  return (tool.split('__').pop() ?? '').toLowerCase()
}

/** Marks a tracker call whose issue number is present but unusable ({}, "abc", -1): never the fine branch. */
export const BAD_SHAPE = '?bad-issue-number'

/** The tracker issue an MCP call targets; undefined for another repo, a PR or no number at all. */
function mcpTarget(args: Record<string, unknown>): string | undefined {
  const owner = String(args.owner ?? '')
  const repo = String(args.repo ?? '')
  const n = args.issue_number ?? args.issueNumber
  if (!isTracker(owner, repo)) return undefined
  if (n === undefined || n === null) return undefined
  const usable = (typeof n === 'number' && Number.isInteger(n) && n > 0) || (typeof n === 'string' && /^\d+$/.test(n.trim()))
  return usable ? ref(repo, String(n).trim()) : `${repo.toLowerCase()}#${BAD_SHAPE}`
}

/** One `gh api` call inside a shell command: its issue, whether it reads comments, writes, or posts a comment. */
type GhCall = { issue: string; readsComments: boolean; writes: boolean; posted: boolean }

const ISSUE_PATH = /(?:^|[\s'"/])repos\/([\w.-]+)\/([\w.-]+)\/issues\/(\d+)(\/comments)?(?=[\s'"?]|$)/
const WRITE_METHOD = /(?:-X|--method)[\s=]+['"]?(POST|PATCH|PUT|DELETE)\b/i
const GET_METHOD = /(?:-X|--method)[\s=]+['"]?GET\b/i
// gh api sends POST when any field or input is given and no method is named.
const FIELDS = /(?:^|\s)(?:-f|-F|--field|--raw-field|--input)(?:[\s=])/
// Input fed in by a pipe or a redirect: gh only reads it with --input, but a reviewer (and a later edit) can
// easily turn it into a body, so it never counts as a read; without an explicit GET it counts as a write.
const FED = /(?:^|\s)<{1,2}/

// A loop over written-out numbers is read as the calls it makes: 96 comment reads of one session on 2026-12-23 had
// this form and none was recorded (WORK-2932). Any other list stays unknown.
const LOOP = /\bfor\s+(\w+)\s+in((?:\s+\d+)+)\s*[;\n]\s*do\b([\s\S]*?[;\n])\s*done\b/g

function unrolled(command: string): string {
  return command.replace(LOOP, (_all, name: string, list: string, body: string) => {
    const use = new RegExp(`\\$(?:${name}\\b|\\{${name}\\})`, 'g')
    return list.trim().split(/\s+/).map(n => body.replace(use, n)).join('\n')
  })
}

const TOKEN = /\\[\s\S]|'[^']*'|"(?:\\[\s\S]|[^"\\])*"|&&|[;|\n`()]/g

/** A `gh api` segment cut where its own command ends, spaces around the separator or not, and what follows. The next
 *  command's heredoc, redirect or -f made a plain comment read look like a write (WORK-2932). A quoted string that
 *  holds a space is blanked: the `;`, `|`, `<` or `-f` in a jq program or a comment body is text, not shell. */
function ownCommand(seg: string): { body: string; rest: string } {
  let body = ''
  let at = 0
  let depth = 0
  for (const m of seg.matchAll(TOKEN)) {
    const t = m[0]
    if (t === '(') depth++
    else if (t === ')' && depth > 0) depth--
    else if (depth === 0 && /^(?:&&|[;|\n`)])$/.test(t)) return { body: body + seg.slice(at, m.index), rest: seg.slice(m.index) }
    if (/^['"][\s\S]*\s/.test(t)) {
      body += seg.slice(at, m.index) + "''"
      at = m.index + t.length
    }
  }
  return { body: body + seg.slice(at), rest: '' }
}

/** Every `gh api` segment of a shell command that names a tracker issue, in order. */
export function ghCalls(command: string): GhCall[] {
  const out: GhCall[] = []
  const segs = unrolled(command).split(/(?=\bgh\s+api\b)/)
  segs.forEach((seg, i) => {
    if (!/^gh\s+api\b/.test(seg.trim())) return
    const { body, rest } = ownCommand(seg)
    const m = body.match(ISSUE_PATH)
    const [, owner = '', repo = '', num = '', tail] = m ?? []
    if (!m || !isTracker(owner, repo)) return
    const before = (segs[i - 1] ?? '').trimEnd()
    const fed = (before.endsWith('|') && !before.endsWith('||')) || FED.test(body)
    // `a || gh api …` may never run, and `gh api … || true` hides a failed call behind a passing command:
    // neither earns read credit (fail closed on shell control flow). Writes still count either way.
    const masked = before.endsWith('||') || /^[\s)"`]*\|\|/.test(rest)
    const explicitGet = GET_METHOD.test(body)
    const writes = WRITE_METHOD.test(body) || (!explicitGet && (FIELDS.test(body) || fed))
    // A comment that was really sent: piped-in text without a field or --input is a write by caution only.
    const posted = Boolean(tail) && writes && !masked && FIELDS.test(body)
    out.push({ issue: ref(repo, num), readsComments: Boolean(tail) && !writes && !fed && !masked, writes, posted })
  })
  return out
}

/** Issues this call counts as READING the comments of (recorded once the call succeeded). The session's own comment
 *  counts: it is then the newest one, and the session wrote it. */
export function readsOf(tool: string, input: Record<string, unknown>): string[] {
  if (tool === 'Bash') return ghCalls(String(input.command ?? '')).filter(c => c.readsComments || c.posted).map(c => c.issue)
  if (!GITHUB_MCP.test(tool)) return []
  const leaf = leafOf(tool)
  if (leaf !== 'add_issue_comment' && !(leaf === 'issue_read' && String(input.method ?? '').toLowerCase() === 'get_comments')) return []
  const t = mcpTarget(input)
  // A bad-shape read names no issue, so it never covers a write.
  return t && !t.endsWith(BAD_SHAPE) ? [t] : []
}

/** Issues this call WRITES to (comment, edit, close), with any comment reads earlier in the same command. */
export function writesOf(tool: string, input: Record<string, unknown>): { writes: string[]; readFirst: string[] } {
  if (tool === 'Bash') {
    const calls = ghCalls(String(input.command ?? ''))
    const writes: string[] = []
    const readFirst: string[] = []
    for (const c of calls) {
      if (c.readsComments) readFirst.push(c.issue)
      if (c.writes && !readFirst.includes(c.issue)) writes.push(c.issue)
    }
    return { writes, readFirst }
  }
  if (!GITHUB_MCP.test(tool)) return { writes: [], readFirst: [] }
  const leaf = leafOf(tool)
  const isWrite = leaf === 'add_issue_comment' || leaf === 'update_issue_status' || leaf === 'update_issue' ||
    (leaf === 'issue_write' && String(input.method ?? '').toLowerCase() !== 'create')
  const t = isWrite ? mcpTarget(input) : undefined
  return { writes: t ? [t] : [], readFirst: [] }
}

export function denyText(issue: string, seen: string[]): string {
  const [repo, n] = issue.split('#')
  if (n === BAD_SHAPE) {
    return `${OWN} REFUSED: this write to ${OWNER}/${repo} names an issue_number that is not a plain positive number, ` +
      `so the guard cannot tell which issue it touches. Pass issue_number as a number (for example 261), read that ` +
      `issue's comments, then retry. (LC-2141)`
  }
  return `${OWN} REFUSED: this session has not read ${OWNER}/${issue}'s comments, so it knows the issue's title, ` +
    `labels and open/closed state but not where the work stands; only the newest comment says that (LC-1345 was ` +
    `twice reported live from its title while its newest comment recorded it dormant). Read them first, then retry:\n` +
    `  issue_read(method="get_comments", owner="${OWNER}", repo="${repo}", issue_number=${n})\n` +
    `  or: gh api "repos/${OWNER}/${repo}/issues/${n}/comments?per_page=100"\n` +
    `Read the NEWEST comment. Only these count as a read: the two calls above with the number written out (or a loop like ` +
    `\`for n in 12 13; do gh api ".../issues/$n/comments"; done\`), and this session's own comment. A Python script, a saved ` +
    `file or any other variable is not seen. Recorded so far in this session: ${seen.length ? seen.join(', ') : 'none'}. (LC-2141)`
}

/** Deny for the first written issue with no recorded comment read; allow otherwise. */
export function judge(tool: string, input: Record<string, unknown>, reads: string[]): Verdict {
  const { writes } = writesOf(tool, input)
  const missing = writes.find(w => w.endsWith(BAD_SHAPE)) ?? writes.find(w => !reads.includes(w))
  return missing ? { kind: 'deny', text: denyText(missing, [...reads].sort()) } : { kind: 'allow' }
}

/** Shadow through SHADOW_UNTIL inclusive (UTC date of nowMs). */
export function inShadow(nowMs: number): boolean {
  return new Date(nowMs).toISOString().slice(0, 10) <= SHADOW_UNTIL
}

export const shadowOf = (text: string) =>
  `${OWN} SHADOW would-deny (enforced from the day after ${SHADOW_UNTIL}; the call ran): ` +
  text.replace(`${OWN} REFUSED: `, '')
