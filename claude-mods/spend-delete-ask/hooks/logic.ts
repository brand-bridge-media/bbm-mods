// Which tool calls ask the operator first (LCH-528, operator gate: irreversible money/data).
// Kept as a list, not a pattern: a broad `*__delete_*` would also ask before routine,
// reversible cleanup (a session deleting its own scheduled check-in) and stall unattended
// sessions. A tool named here asks; anything else is untouched.
//
// Roominate is deliberately NOT here (LC-2370, 2026-11-25). Its spend is governed by
// roominate-order-guard: every Roominate writer is refused except create_from_product inside a claimed
// `pick_images` order, capped at the operator's token ceiling written into that order (the operator's
// yes, given once per order). An ask on top of that has nobody to answer it: the only legitimate caller
// is the unattended "Roominate image orders" task, which sat waiting on this prompt forever (orders
// 07c87210 and 2c796fcc, 2026-11-25). Two mods judging one tool also breaks one-job-per-mod.

/** Every tool on these MCP servers moves money. */
export const MONEY_SERVERS = ['mcp__Stripe__']

/** Tools that bill, invoice, buy or spend a finite balance. */
export const MONEY_TOOLS: readonly string[] = [
  'mcp__PayPal__create_invoice',
  'mcp__PayPal__create_bulk_invoices',
  'mcp__PayPal__send_invoice',
  'mcp__PayPal__send_bulk_invoices',
  'mcp__PayPal__create_payment_link',
  'mcp__Insert_Link__add_guest_post_to_cart',
  'mcp__Insert_Link__add_link_insertion_to_cart',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_sales_create_invoice',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_sales_send_invoice',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_sales_create_recurring_invoice',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_sales_create_payment_link',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_sales_send_payment_link',
  'mcp__plugin_small-business_intuit-quickbooks__qbo_payroll_create_employee',
  'mcp__plugin_small-business_intuit-quickbooks__money_onboarding_application_submit',
  'mcp__plugin_small-business_intuit-quickbooks__quickbooks_transaction_import',
  'mcp__Mercury__requestSendMoney',
  'mcp__Mercury__requestTransferMoney',
  'mcp__Insert_Link__create_order',
  'mcp__Insert_Link__confirm',
  'mcp__Supabase__create_project',
  'mcp__Supabase__create_branch',
  'mcp__Supabase_Muni__create_branch',
]

/** What a yes does, for tools whose name does not say it. */
const SPENDS: Record<string, string> = {
  'mcp__Mercury__requestSendMoney': 'it asks Mercury to pay someone from the company bank account',
  'mcp__Mercury__requestTransferMoney': 'it asks Mercury to move money between two of the company bank accounts',
  'mcp__Insert_Link__create_order': 'it orders the paid links in the cart',
  'mcp__Insert_Link__confirm': 'it pays for a link order from the Insert.Link balance',
  'mcp__Supabase__create_project': 'it opens a new Supabase project, which can add to the monthly bill',
  'mcp__Supabase__create_branch': 'it starts a second copy of the database, billed by the hour while it exists',
  'mcp__Supabase_Muni__create_branch': 'it starts a second copy of the database, billed by the hour while it exists',
}

/** Tools that send an email at once (WORK-2876). Drafts, labels and reads stay silent. */
export const OUTBOUND_TOOLS: readonly string[] = [
  'mcp__Gmail__send_message',
  'mcp__Gmail__reply',
  'mcp__Gmail__forward',
]

/** Deletes and trash on systems with no undo from a session. */
export const DESTRUCTIVE_TOOLS: readonly string[] = [
  'mcp__Airtable__delete_records_for_table',
  'mcp__Airtable__delete_table',
  'mcp__Airtable__delete_automation',
  'mcp__Airtable__delete_interface',
  'mcp__Airtable__delete_page',
  'mcp__Notion__notion-delete-pages',
  'mcp__Notion__notion-delete-databases',
  'mcp__Google_Drive__trash_file',
  'mcp__GitHub_Custom__delete_repository',
  'mcp__GitHub_Custom__delete_file',
  'mcp__github__delete_file',
  'mcp__Cloudflare_Developer_Platform__d1_database_delete',
  'mcp__Cloudflare_Developer_Platform__kv_namespace_delete',
  'mcp__Cloudflare_Developer_Platform__r2_bucket_delete',
  'mcp__Cloudflare_Developer_Platform__hyperdrive_config_delete',
  'mcp__Supabase__delete_branch',
  'mcp__Supabase__reset_branch',
  'mcp__Supabase__pause_project',
  'mcp__Tailwind_-_Pinterest__delete_board',
  'mcp__Beehive__delete_podcast_show',
  'mcp__Beehive__delete_podcast_episode',
]

/**
 * Webflow actions that ask, by ACTION and not by tool: the same tool also polls a restore's progress, which must stay
 * silent (bbm-work#3158). A restore puts the whole site back to an old copy. Matched on any server, because the
 * Webflow connector's name is an id in some environments.
 */
export const WEBFLOW_ACTIONS: Record<string, string> = {
  restore_site_backup: 'puts the whole Webflow site back to an older copy and locks it until that finishes',
}
const WEBFLOW_SITE_TOOL = /^mcp__.*__data_site_\w+_tool$/

/** The ask text for a Webflow call that carries one of WEBFLOW_ACTIONS, or undefined. */
export function askForAction(tool: string, input: unknown): string | undefined {
  if (!WEBFLOW_SITE_TOOL.test(tool)) return undefined
  const o = input as any
  for (const list of [o?.actions, o?.input?.actions]) {
    for (const a of Array.isArray(list) ? list : []) {
      for (const k of Object.keys(a ?? {})) {
        if (Object.hasOwn(WEBFLOW_ACTIONS, k)) {
          return `[mod:spend-delete-ask] ${tool} ${k} ${WEBFLOW_ACTIONS[k]}. Approve only if the operator asked for exactly this.`
        }
      }
    }
  }
  return undefined
}

const MONEY = new Set(MONEY_TOOLS)
const OUTBOUND = new Set(OUTBOUND_TOOLS)
const DESTRUCTIVE = new Set(DESTRUCTIVE_TOOLS)

/** The ask text for a tool, or undefined when it does not ask. */
export function askFor(tool: string): string | undefined {
  if (MONEY.has(tool) || MONEY_SERVERS.some(p => tool.startsWith(p))) {
    const what = SPENDS[tool] ? `: ${SPENDS[tool]}` : ''
    return `[mod:spend-delete-ask] ${tool} moves money or spends a balance${what}. Approve only if the operator asked for exactly this.`
  }
  if (OUTBOUND.has(tool)) {
    return `[mod:spend-delete-ask] ${tool} sends an email from the operator's mailbox right away. It leaves the company and cannot be taken back. Approve only if the operator asked for exactly this.`
  }
  if (DESTRUCTIVE.has(tool)) {
    return `[mod:spend-delete-ask] ${tool} deletes something a session cannot restore. Approve only if the operator asked for exactly this.`
  }
  return undefined
}
