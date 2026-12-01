// refresh-order-guard (LC-2683). One job: a refresh ORDER job is answered only by its owning program, on its order.
//
// Why (operator decision 2026-12-01): the Refresh Engine Map says a refresh step that belongs to another track is an
// ORDER. The spine places it, the owning program answers it on the order, the spine records the answer and moves on.
// On velvet-sofa run 305eab3b sessions went around that: a Refresh Engine thread hand-built heading sets, and SEO sent
// its 10 headings as board request #405 and a chat message. The spine already ignores such writes (LC-2682,
// webflow/bulk-operations/refresh-spine/answer_gate.py reads only an order's recorded answer), so a hand-written answer
// is wasted work that looks like progress. This mod is the in-session early warning: nobody spends a turn on a path
// that does not count.
//
// What it does:
//   DENY  record_refresh_step / set_refresh_run_job / mark_hand_work that sets an order job to done, or writes a
//         receipt carrying an "output" onto it. Any other status (ready = a re-send, working, blocked, skipped) passes.
//   ASK   ask_track / respond / follow_up whose text carries a heading list for a run ("Best Overall ..." plus more
//         "Best ..." headings, plus a run id or article slug).
// Order job keys are DATA: every job with kind "order" in refresh-spine/work_lists.json of the session's clone. No
// clone = allow with a NOT CHECKED note, never a silent pass.
//
// Rollout (operating value 1, LC-2141): it does not guard money or a publish, so it logs before it blocks. Until
// SHADOW_UNTIL (inclusive, UTC) a deny or ask is a "SHADOW would-deny / would-ask" note and toast and the call runs.
// From the day after, it enforces by itself. Review the reason by REVIEW_BY: if the spine's own refusal (answer_gate)
// has made hand writes rare, or the order contract changed, retire or reword this mod.

export const NAME = 'refresh-order-guard'
export const OWN = `[mod:${NAME}]`
export const SHADOW_UNTIL = '2026-12-04'
export const REVIEW_BY = '2027-03-01'
export const WORK_LISTS_REL = 'webflow/bulk-operations/refresh-spine/work_lists.json'

const STEP_FNS = ['record_refresh_step', 'set_refresh_run_job', 'mark_hand_work'] as const
const BOARD_FNS = ['ask_track', 'respond', 'follow_up'] as const
const KEY_ARGS = ['p_job_key', 'p_section_id']
const STATUS_ARGS = ['p_status', 'p_state']

export type Verdict =
  | { kind: 'allow' }
  | { kind: 'deny'; text: string }
  | { kind: 'ask'; text: string }
  | { kind: 'note'; text: string } // NOT CHECKED: allowed, but said out loud

/** Every job key with kind "order" across all work lists, or undefined when the file is unreadable. */
export function orderKeys(workListsJson: string): Set<string> | undefined {
  try {
    const d = JSON.parse(workListsJson)
    const keys = new Set<string>()
    for (const list of Object.values(d?.lists ?? {})) {
      for (const job of ((list as any)?.jobs ?? []) as any[]) {
        if (job && job.kind === 'order' && typeof job.key === 'string') keys.add(job.key)
      }
    }
    return keys.size ? keys : undefined
  } catch { return undefined }
}

/** The text inside the balanced parentheses starting at `open` (an index of '('), quote-aware. */
function balanced(text: string, open: number): string {
  let depth = 0
  let quote: string | null = null
  for (let i = open; i < text.length; i++) {
    const c = text[i]!
    if (quote) {
      if (c === quote) {
        if (text[i + 1] === quote) { i++; continue } // '' escape inside a SQL string
        quote = null
      }
      continue
    }
    if (c === "'" || c === '"') { quote = c; continue }
    if (c === '(') depth++
    else if (c === ')') { depth--; if (depth === 0) return text.slice(open + 1, i) }
  }
  return text.slice(open + 1)
}

/** Split an argument list on top-level commas (quotes and nested brackets respected). */
function splitArgs(inner: string): string[] {
  const out: string[] = []
  let depth = 0
  let quote: string | null = null
  let cur = ''
  for (let i = 0; i < inner.length; i++) {
    const c = inner[i]!
    cur += c
    if (quote) {
      if (c === quote) { if (inner[i + 1] === quote) { cur += inner[++i]; continue } quote = null }
      continue
    }
    if (c === "'" || c === '"') quote = c
    else if (c === '(' || c === '[' || c === '{') depth++
    else if (c === ')' || c === ']' || c === '}') depth--
    else if (c === ',' && depth === 0) { out.push(cur.slice(0, -1).trim()); cur = '' }
  }
  if (cur.trim()) out.push(cur.trim())
  return out
}

/** A SQL literal 'x' (with an optional ::cast) as plain text; anything else (a variable, a subquery) is undefined. */
function literal(v: string | undefined): string | undefined {
  if (v === undefined) return undefined
  const m = /^(?:E)?'((?:[^']|'')*)'(?:\s*::\s*\w+)?$/is.exec(v.trim())
  return m ? m[1]!.replace(/''/g, "'") : undefined
}

type Call = { fn: string; key?: string; status?: string; text: string }

/** Calls of `fns` in a SQL statement: positional or named (=> / :=) arguments. */
export function sqlCalls(sql: string, fns: readonly string[]): Call[] {
  const out: Call[] = []
  const re = new RegExp(`\\b(?:public\\s*\\.\\s*)?(${fns.join('|')})\\s*\\(`, 'gi')
  let m: RegExpExecArray | null
  while ((m = re.exec(sql))) {
    const inner = balanced(sql, m.index + m[0].length - 1)
    const pos: string[] = []
    const named: Record<string, string> = {}
    for (const a of splitArgs(inner)) {
      const n = /^(p_\w+)\s*(?:=>|:=)\s*([\s\S]*)$/i.exec(a)
      if (n) named[n[1]!.toLowerCase()] = n[2]!
      else pos.push(a)
    }
    const pick = (names: string[], i: number) => {
      for (const k of names) if (named[k] !== undefined) return literal(named[k])
      return literal(pos[i])
    }
    out.push({ fn: m[1]!.toLowerCase(), key: pick(KEY_ARGS, 1), status: pick(STATUS_ARGS, 2), text: inner })
  }
  return out
}

/** A shell value like "$JOB" or "\${STATUS}" is not known until the shell runs: unread, like a SQL variable
 * (fourth CI review of #5007). */
function resolved(v: string): string | undefined {
  return v.includes('$') ? undefined : v
}

/** PostgREST calls in a shell command: .../rest/v1/rpc/<fn> with a JSON body of p_* fields. Each JSON object in the
 * command is judged on its own (CI review #5007 finding 1): a decoy object elsewhere in the command never lends the real
 * body its key or status. */
export function rpcCalls(command: string, fns: readonly string[]): Call[] {
  // The REST path (curl, wget, python requests) or a supabase-js / supabase-py .rpc('<fn>', {...}) call.
  const m = new RegExp(`/rpc/(${fns.join('|')})\\b|\\.rpc\\(\\s*['"](${fns.join('|')})['"]`, 'i').exec(command)
  if (!m) return []
  const fn = (m[1] ?? m[2])!.toLowerCase()
  const text = command.replace(/\\"/g, '"')
  const out: Call[] = []
  for (const { start, body } of jsonObjects(text)) {
    if (text[start - 1] === '$') continue // a shell ${VAR}, not a body
    let key: string | undefined
    let status: string | undefined
    try {
      // A real JSON body: read its own top-level fields.
      const o = JSON.parse(body)
      const pick = (names: string[]) => { for (const k of names) if (typeof o?.[k] === 'string') return resolved(o[k]); return undefined }
      key = pick(KEY_ARGS)
      status = pick(STATUS_ARGS)
    } catch {
      // Not strict JSON (shell variables inside): top-level fields only, nested objects and strings blanked first.
      let flat = body.slice(1, -1).replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'/g, q => q.replace(/[{}]/g, ' '))
      while (/\{[^{}]*\}/.test(flat)) flat = flat.replace(/\{[^{}]*\}/g, '<>')
      const field = (names: string[]) => {
        for (const k of names) {
          const f = new RegExp(`["']?\\b${k}\\b["']?\\s*:\\s*["']([^"']*)["']`, 'i').exec(flat)
          if (f) return resolved(f[1]!)
        }
        return undefined
      }
      key = field(KEY_ARGS)
      status = field(STATUS_ARGS)
    }
    out.push({ fn, key, status, text: body })
  }
  return out.length ? out : [{ fn, text }]
}

/** Top-level {...} spans of a text, quote-aware for JSON strings (CI review #5007: a "}" inside a string value
 * never ends an object). */
export function jsonObjects(text: string): { start: number; body: string }[] {
  const out: { start: number; body: string }[] = []
  let depth = 0
  let start = -1
  let quote: string | null = null
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!
    if (quote) {
      if (c === '\\') i++
      else if (c === quote) quote = null
      continue
    }
    // Inside an object a quote opens a string (JSON's ", or ' in a JS / Python literal); outside, it is shell quoting.
    if ((c === '"' || c === "'") && depth > 0) quote = c
    else if (c === '{') { if (depth++ === 0) start = i }
    else if (c === '}' && depth > 0 && --depth === 0) out.push({ start, body: text.slice(start, i + 1) })
  }
  return out
}

/** A receipt that carries an "output" key: JSON ("output": ...) or jsonb_build_object('output', ...). */
export function writesOutput(text: string): boolean {
  return /["']output["']\s*[:,]/i.test(text.replace(/\\"/g, '"'))
}

function isOrderKey(key: string, orders: Set<string>): boolean {
  return orders.has(key) || [...orders].some(k => key.startsWith(`${k}:`))
}

export const DENY_TEXT = (fn: string, key: string, why: string) =>
  `${OWN} ${fn} would ${why} the ORDER job "${key}". An order job's answer comes only from the program that owns ` +
  `the order (refresh_orders, report/finish), never from a session: the spine reads nothing else (LC-2682, ` +
  `answer_gate.py), so this write would be ignored. If the answer is wrong or missing, fix the owning program; the ` +
  `spine re-sends the order by itself when that program changes (LC-2677/LC-2682). Setting the job back to ready (a ` +
  `re-send), blocked or skipped is allowed. Operator decision 2026-12-01, LC-2683.`

export const NOT_CHECKED = (fn: string, computed?: 'key' | 'status' | 'body') =>
  `${OWN} NOT CHECKED: ${fn} may set a refresh job to done or write its output, but ` +
  (computed === 'body' ? 'its request body is not written out in the command' :
    computed ? `its ${computed === 'key' ? 'job key' : 'status'} is not a plain literal` : `no bbm-infrastructure clone with ${WORK_LISTS_REL} was found (set BBM_INFRA_PATH)`) +
  `, so the guard cannot tell whether it is an ORDER job. Order jobs (keyword_plan, ` +
  `pick_options, pick_ready, link_check, draft_*) are answered only by their owning program (LC-2683).`

export const ASK_TEXT =
  `${OWN} This board message carries a heading list for a refresh run. A heading plan reaches a run only as the ` +
  `answer to its keyword_plan order (LC-2682): a plan sent by board or chat is never read. Is this a request to fix ` +
  `the program, not a plan to use? (LC-2683)`

/** The verdict on one SQL statement or shell command, given the order keys (undefined = no clone). */
export function judge(text: string, isShell: boolean, orders: Set<string> | undefined): Verdict {
  const steps = isShell ? rpcCalls(text, STEP_FNS) : sqlCalls(text, STEP_FNS)
  // Every call is judged before anything is returned: a deny anywhere wins over a NOT CHECKED note from an earlier
  // call or a decoy object (third CI review of #5007, findings 2 and 3).
  let note: string | undefined
  for (const c of steps) {
    const done = (c.status ?? '').trim().toLowerCase() === 'done'
    const output = writesOutput(c.text)
    // A computed status on an order job cannot be read either: NOT CHECKED, never a silent pass.
    if (!done && !output && c.status === undefined && c.key !== undefined && orders && isOrderKey(c.key, orders)) {
      note ??= NOT_CHECKED(c.fn, 'status')
      continue
    }
    // Neither the key nor the status can be read (variables, a "$BODY", a file): it cannot be inspected.
    if (!done && !output && c.key === undefined && c.status === undefined) { note ??= NOT_CHECKED(c.fn, isShell ? 'body' : 'key'); continue }
    if (!done && !output) continue
    // A computed key, or no clone to read the order keys from: say so.
    if (c.key === undefined || !orders) { note ??= NOT_CHECKED(c.fn, c.key === undefined ? 'key' : undefined); continue }
    if (isOrderKey(c.key, orders)) return { kind: 'deny', text: DENY_TEXT(c.fn, c.key, done ? 'set to done' : 'write an output onto') }
  }
  if (note) return { kind: 'note', text: note }
  const board = isShell ? rpcCalls(text, BOARD_FNS) : sqlCalls(text, BOARD_FNS)
  if (board.some(c => carriesHeadingList(c.text))) return { kind: 'ask', text: ASK_TEXT }
  return { kind: 'allow' }
}

/** "Best Overall" plus at least two more "Best ..." headings, plus a run id or an article slug. */
export function carriesHeadingList(text: string): boolean {
  if (!/\bBest\s+Overall\b/i.test(text)) return false
  const headings = text.match(/\bBest\s+(?:Overall|for\b|[A-Z][\w-]*)/g) ?? []
  if (headings.length < 3) return false
  const runId = /\b[0-9a-f]{8}(?:-[0-9a-f]{4}){0,3}(?:-[0-9a-f]{12})?\b/.test(text)
  const slug = /\b[a-z0-9]+(?:-[a-z0-9]+){2,}\b/.test(text)
  return runId || slug
}

/** Shadow until SHADOW_UNTIL inclusive (UTC date of `nowMs`). */
export function inShadow(nowMs: number): boolean {
  return new Date(nowMs).toISOString().slice(0, 10) <= SHADOW_UNTIL
}

export const shadowOf = (v: { kind: 'deny' | 'ask'; text: string }) =>
  `${OWN} SHADOW would-${v.kind} (enforced from the day after ${SHADOW_UNTIL}; the call ran): ` +
  v.text.slice(OWN.length + 1)

/** What the PreToolUse handler returns: the engine's own permission prompt carries an enforced ask (an unanswered ask
 * refuses). In the shadow days, and for every other verdict, nothing (the tool.call handler notes it instead). */
export function askOut(v: Verdict, shadow: boolean): { ask: string } | undefined {
  return v.kind === 'ask' && !shadow ? { ask: v.text } : undefined
}
