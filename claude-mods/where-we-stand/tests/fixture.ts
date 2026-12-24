import { mock } from 'claude-code/testing'

// One fake world: the Python joint answers by command (the logic has its own --selftest), the Supabase /
// GitHub MCP answer from tables the test controls, and the engine beneath the plugin records what got through.

export type World = {
  trigger?: Record<string, unknown> // what `trigger` answers (default: nothing)
  triggers?: Record<string, unknown>[] // or, in order, one answer per `trigger` call (then nothing)
  tickets?: string[] // what `discover` finds
  prs?: number[]
  failSql?: string // any execute_sql whose text contains this answers isError
  failIssue?: boolean // every issue_read answers isError
  comments?: number // how many comments the issue says it has (default 1)
  aliases?: string[] // what parse_issues finds: the retired Jira key of the issue
  like?: string // and its title
  throwProcess?: boolean
  noCard?: boolean // render answers nothing
  branch?: string // what `git rev-parse --abbrev-ref HEAD` prints
  ownTicket?: string // what branch_ticket finds
  gate?: Record<string, unknown> // what `gate` answers
  mootEvidence?: unknown // what parse_production answers for the MOOT read (default: a well-formed empty read)
  throwMootSql?: boolean // the second execute_sql of SQL:production (the moot read) throws
  mootRefsBroken?: boolean // moot_refs answers nothing usable
  mootNeeded?: boolean // moot_refs finds an open decision (LC-1907)
  moot?: Record<string, unknown> // what the card's `moot` receipt summary says
  tools?: string[] // what `tool.list` answers (names, as the model sees them)
  servers?: string[] // the only MCP server names that exist: any other `mcp.call` throws, as the engine does
  t2Prs?: number[] // what `t2_prs` finds (LCH-663)
  t2Order?: Record<string, unknown> // what `t2_order` answers
}

const env = (rows: unknown[]) => ({ isError: false, content: [{ type: 'text', text: 'Below...\n<untrusted-data-x>\n' + JSON.stringify(rows) + '\n</untrusted-data-x>' }] })

export function world(on: any, w: World = {}) {
  mock.store(on)
  const toasts: string[] = []
  const cmds: any[] = []
  const mcp: { server: string; tool: string; args: any }[] = []
  const reached: any[] = []
  const fail = { noCardOnce: false }
  let prodSql = 0
  let parses = 0 // parse_production runs once for the topic and, when an open decision exists, once more for the moot read
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('process.run', (_$: any, e: any) => {
    if (w.throwProcess) throw new Error('spawn failed')
    if (e.argv[0] === 'git') return { value: { exitCode: 0, stdout: (w.branch ?? 'main') + '\n', stderr: '' } } as any
    const p = JSON.parse(String(e.init?.stdin ?? '{}'))
    cmds.push(p)
    const out: Record<string, unknown> = {
      trigger: p.cmd !== 'trigger' ? {} : w.triggers ? (w.triggers.shift() ?? {}) : (w.trigger ?? {}),
      sql_knowledge: { sql: 'SQL:knowledge' },
      sql_production: { sql: 'SQL:production', asked: { slugs: [] } },
      parse_knowledge: { evidence: { ok: !p.error, from: 'knowledge' } },
      parse_production: p.cmd === 'parse_production' && ++parses >= 2 && 'mootEvidence' in w ? { evidence: w.mootEvidence } : { evidence: { ok: !p.error, articles: [], runs: [], from: 'production' } },
      discover: { tickets: w.tickets ?? [], prs: w.prs ?? [] },
      parse_issues: { evidence: { ok: true, from: 'issue' }, aliases: w.aliases ?? [], like: w.like ?? '' },
      parse_prs: { evidence: { ok: !p.error, from: 'github' } },
      normalize: { kind: p.kind ?? 'diagnosis', topic: [...(p.tickets ?? []), ...(p.terms ?? []), ...(p.prs ?? []).map((n: number) => `#${n}`)].join(' '), tickets: p.tickets ?? [], terms: p.terms ?? [], prs: p.prs ?? [] },
      branch_ticket: { tickets: w.ownTicket ? [w.ownTicket] : [] },
      moot_refs: w.mootRefsBroken ? {} : { needed: !!w.mootNeeded, tickets: ['WORK-1755'], runs: ['f312eb7b'], slugs: ['best-kid-pet-friendly-sofas'] },
      gate: w.gate ?? {},
      t2_prs: { prs: w.t2Prs ?? [] },
      t2_order: w.t2Order ?? {},
      render: w.noCard || (p.cmd === 'render' && fail.noCardOnce && !(fail.noCardOnce = false)) ? {} : { card: 'WHERE WE STAND — x (as of 2026-10-22)\nVERDICT: CONFLICT\nline', ...(w.moot ? { moot: w.moot } : {}) },
    }
    return { value: { exitCode: 0, stdout: JSON.stringify(out[p.cmd] ?? {}), stderr: '' } } as any
  })
  if (w.tools) on('tool.list', () => ({ value: w.tools!.map(name => ({ name, description: '', mcp: name.startsWith('mcp__') })) }) as any)
  on('mcp.call', (_$: any, e: any) => {
    mcp.push({ server: e.server, tool: e.tool, args: e.args })
    if (w.throwMootSql && e.tool === 'execute_sql' && String(e.args?.query) === 'SQL:production' && ++prodSql === 2) throw new Error('boom')
    if (w.servers && !w.servers.includes(e.server)) throw new Error(`$.mcp.call: no connected MCP tool "${e.tool}" on a server named "${e.server}"`)
    const q = String(e.args?.query ?? '')
    if (e.tool === 'execute_sql' && w.failSql && q.includes(w.failSql)) return { value: { isError: true, content: [{ type: 'text', text: 'boom' }] } } as any
    if (e.tool === 'pull_request_read' && e.args?.method === 'get_status') return { value: { isError: false, content: [{ type: 'text', text: '{"sha":"abc123","statuses":[{"context":"quick","state":"pending"}]}' }] } } as any
    if (e.tool === 'pull_request_read' && e.args?.method === 'get_check_runs') return { value: { isError: false, content: [{ type: 'text', text: '{"total_count":1,"check_runs":[{"name":"tests","status":"completed","conclusion":"failure","id":1}]}' }] } } as any
    if (e.tool === 'pull_request_read') return { value: { isError: false, content: [{ type: 'text', text: '{"state":"closed","merged":true}' }] } } as any
    if (e.tool === 'list_edge_functions') return { value: env([{ slug: 'catalog-ingest', version: 3, updated_at: 1 }]) } as any
    if (e.tool === 'issue_read' && w.failIssue) return { value: { isError: true, content: [{ type: 'text', text: 'boom' }] } } as any
    if (e.tool === 'issue_read' && e.args?.method === 'get') return { value: { isError: false, content: [{ type: 'text', text: JSON.stringify({ issue: { state: 'open', comments: w.comments ?? 1 } }) }] } } as any
    if (e.tool === 'issue_read') return { value: { isError: false, content: [{ type: 'text', text: '{"comments":[]}' }] } } as any
    return { value: env([{ j: {} }]) } as any
  })
  on('tool.call', (_$: any, e: any) => { reached.push(e); return { result: 'ok', text: 'ok' } as any })
  return { toasts, cmds, mcp, reached, fail }
}

export const ISSUE = { tool: 'mcp__github__issue_read', method: 'get', owner: 'brand-bridge-media', repo: 'bbm-work', issue_number: 1345 } as any
export const DIAG = { tool: 'mcp__Supabase__execute_sql', project_id: 'p', query: "select * from pipeline_health_log where details ilike '%catalog-ingest%'" } as any
export const TICKET_TRIGGER = { kind: 'ticket-status', topic: 'WORK-1345', tickets: ['WORK-1345'], terms: [] }
export const DIAG_TRIGGER = { kind: 'diagnosis', topic: 'catalog-ingest', tickets: [], terms: ['catalog-ingest'] }
