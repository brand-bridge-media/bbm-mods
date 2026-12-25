// Which GitHub issue a tool call worked on or commented on (bbm-work #3052). Jira was cancelled on
// 2026-12-21; the operator's naming line gives each issue repo one key. Pure, so tests call it directly.

const OWNER = 'brand-bridge-media'
const KEY_OF: Record<string, string> = { 'bbm-work': 'WORK', 'bbm-health-issues': 'HEALTH', bbm: 'BBM' }
const REPOS = 'bbm-work|bbm-health-issues|bbm'

const KEY = /\b(WORK|HEALTH|BBM)-?(\d{1,5})\b/i
// The first issue key in a text: `WORK-261 Status card`, or a branch such as `work261-card`.
export const keyIn = (s: unknown): string | undefined => {
  const m = KEY.exec(String(s ?? ''))
  return m ? `${m[1].toUpperCase()}-${m[2]}` : undefined
}

export type Seen = { served: string[]; commented: string[]; prs: number; commits: number }
const none = (): Seen => ({ served: [], commented: [], prs: 0, commits: 0 })

// A GitHub connector call, on any server name. `name` is the part after the last `__`.
export function fromConnector(name: string, input: any): Seen {
  const seen = none()
  if (name === 'create_pull_request') {
    const k = keyIn(input?.title) ?? keyIn(input?.head)
    return { ...seen, prs: 1, served: k ? [k] : [] }
  }
  const prefix = String(input?.owner ?? '').toLowerCase() === OWNER ? KEY_OF[String(input?.repo ?? '').toLowerCase()] : undefined
  const n = Number(input?.issue_number)
  if (!prefix || !Number.isInteger(n) || n < 1) return seen
  if (name === 'add_issue_comment') return { ...seen, commented: [`${prefix}-${n}`] }
  if (name === 'issue_write' && String(input?.method ?? '').toLowerCase() === 'update') return { ...seen, served: [`${prefix}-${n}`] }
  return seen
}

// `gh api` sends a write when it has a body field, unless the method says otherwise.
const METHOD = /(?:-X|--method)[=\s]*["']?([A-Za-z]+)/
const FIELD = /\s(?:-[fF]|--field|--raw-field|--input)\b/
function methodOf(call: string): string {
  const m = METHOD.exec(call)
  return m ? m[1].toUpperCase() : FIELD.test(call) ? 'POST' : 'GET'
}
const ISSUE_PATH = new RegExp(`repos/${OWNER}/(${REPOS})/issues/(\\d{1,5})(/comments)?(?=["'\\s?]|$)`)
const COMMENT_PATH = /\/issues\/\S+\/comments(?=["'\s]|$)/
const PULLS_PATH = /\/pulls(?=["'\s]|$)/
const COMMENT_URL = new RegExp(`github\\.com/${OWNER}/(${REPOS})/issues/(\\d{1,5})#issuecomment-`, 'g')
const NEW_BRANCH = /\bgit\s+(?:checkout\s+(?:-\w+\s+)*-[bB]|switch\s+(?:-\w+\s+)*-[cC]|branch)\b[^\n]*/

// One shell command: branches, commits, and the `gh api` calls in it. `output` is what it printed.
export function fromShell(command: string, output: string): Seen {
  const seen = none()
  const put = (list: string[], k: string | undefined) => { if (k && !list.includes(k)) list.push(k) }
  const cmd = command.replace(/\\\n/g, ' ')
  const commit = /\bgit\s+commit\b[\s\S]*/.exec(cmd)
  if (commit) {
    seen.commits = 1
    put(seen.served, keyIn(commit[0]))
  }
  put(seen.served, keyIn(NEW_BRANCH.exec(cmd)?.[0]))
  for (const [call] of cmd.matchAll(/\bgh\s+api\b[^\n|;&]*/g)) {
    const method = methodOf(call)
    const issue = ISSUE_PATH.exec(call)
    const key = issue ? `${KEY_OF[issue[1]]}-${issue[2]}` : undefined
    if (method === 'POST' && COMMENT_PATH.test(call)) {
      if (issue?.[3]) put(seen.commented, key)
      // The number may sit in a shell variable; the reply names the issue it landed on.
      for (const u of output.matchAll(COMMENT_URL)) put(seen.commented, `${KEY_OF[u[1]]}-${u[2]}`)
    } else if (method === 'PATCH' && issue) {
      put(seen.served, key)
    } else if (method === 'POST' && PULLS_PATH.test(call)) {
      seen.prs += 1
      put(seen.served, keyIn(call))
    }
  }
  return seen
}
