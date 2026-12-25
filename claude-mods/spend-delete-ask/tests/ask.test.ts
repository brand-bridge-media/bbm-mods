import { test, expect } from 'claude-code/testing'

import { askFor, askForAction, askForArgument, DESTRUCTIVE_TOOLS, MONEY_TOOLS } from '../hooks/logic'

test('money tools and every Stripe tool ask, naming money', () => {
  for (const t of [...MONEY_TOOLS, 'mcp__Stripe__create_refund']) expect(askFor(t)).toMatch(/^\[mod:spend-delete-ask\] .*moves money/)
})

test('destructive tools ask, naming the delete', () => {
  for (const t of DESTRUCTIVE_TOOLS) expect(askFor(t)).toMatch(/^\[mod:spend-delete-ask\] .*deletes something/)
})

test('reads and reversible cleanup do not ask', () => {
  for (const t of ['mcp__Mercury__listTransactions', 'mcp__PayPal__list_invoices', 'mcp__claude-code-remote__delete_trigger',
    'mcp__Supabase__execute_sql', 'mcp__Stripeish__x', 'Bash', '']) expect(askFor(t)).toBeUndefined()
})

// WORK-2876: one plain sentence per call, so the person answering knows what a yes does.
for (const [tool, says] of [
  ['mcp__Mercury__requestSendMoney', 'pay someone from the company bank account'],
  ['mcp__Mercury__requestTransferMoney', 'move money between two of the company bank accounts'],
  ['mcp__Insert_Link__create_order', 'orders the paid links in the cart'],
  ['mcp__Insert_Link__confirm', 'pays for a link order from the Insert.Link balance'],
  ['mcp__Insert_Link__accept', 'changes a publisher proposed to a paid link order'],
  ['mcp__Supabase__create_project', 'new Supabase project'],
  ['mcp__Supabase__create_branch', 'billed by the hour'],
  ['mcp__Supabase_Muni__create_branch', 'billed by the hour'],
] as const) {
  test(`${tool} asks as money and says what happens`, () => {
    expect(askFor(tool)).toMatch(/^\[mod:spend-delete-ask\] .*moves money or spends a balance: /)
    expect(askFor(tool)).toContain(says)
    expect(askFor(tool)).toContain('Approve only if the operator asked for exactly this.')
  })
}

for (const tool of ['mcp__Gmail__send_message', 'mcp__Gmail__reply', 'mcp__Gmail__forward']) {
  test(`${tool} asks, saying the email leaves the company`, () => {
    expect(askFor(tool)).toMatch(/^\[mod:spend-delete-ask\] .*sends an email .*leaves the company/)
    expect(askFor(tool)).not.toContain('moves money')
  })
}

test('reads, drafts, labels and cart details of the same services stay silent (WORK-2876)', () => {
  const silent = {
    Mercury: ['getAccounts', 'listTransactions', 'getSendMoneyApprovalRequest', 'listSendMoneyApprovalRequests',
      'getTransferMoneyApprovalRequest', 'getRecipients', 'createBudget', 'setTransactionCategory'],
    Insert_Link: ['get_cart', 'get_order', 'list_orders', 'search_guest_posts', 'domain_lookup', 'prepare_guest_post_for_order',
      'prepare_link_insertion_for_order', 'decline'],
    Gmail: ['search_threads', 'get_thread', 'get_message', 'list_drafts', 'create_draft', 'update_draft', 'delete_draft',
      'create_label', 'label_message', 'unlabel_thread', 'update_message_labels', 'trash_message'],
    Supabase: ['list_projects', 'get_project', 'list_branches', 'apply_migration', 'restore_project'],
  }
  for (const [server, tools] of Object.entries(silent)) {
    for (const t of tools) expect(askFor(`mcp__${server}__${t}`)).toBeUndefined()
  }
})

test('Roominate never asks here: roominate-order-guard owns its spend (LC-2370)', () => {
  // An ask would stall the unattended order task, the only caller the order guard lets through.
  for (const t of ['create_from_product', 'create_scene', 'add_product_to_room', 'edit_image', 'make_video',
    'publish_to_store']) {
    expect(askFor(`mcp__Roominate__${t}`)).toBeUndefined()
    expect(MONEY_TOOLS.some(m => /roominate/i.test(m))).toBe(false)
  }
})

test('an asking tool is toasted for the operator; a plain one passes untouched', async ($: any, on: any) => {
  const toasts: string[] = []
  const reached: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', (_$: any, e: any) => { reached.push(e.tool); return { result: 'ok', text: 'ok' } as any })
  await $.tool.call({ tool: 'mcp__PayPal__list_invoices' })
  expect(toasts.length).toBe(0)
  await $.tool.call({ tool: 'mcp__PayPal__send_invoice', invoice_id: 'i' }).catch(() => undefined)
  expect(toasts[0]).toContain('mcp__PayPal__send_invoice')
  expect(reached).toContain('mcp__PayPal__list_invoices')
})

// The test engine does not model the permission prompt itself (it runs the call on), so the toast is the evidence here.
test('sending an email is toasted for the operator; writing the draft passes untouched (WORK-2876)', async ($: any, on: any) => {
  const toasts: string[] = []
  const reached: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', (_$: any, e: any) => { reached.push(e.tool); return { result: 'ok', text: 'ok' } as any })
  await $.tool.call({ tool: 'mcp__Gmail__create_draft', to: ['a@example.com'], subject: 's', body: 'b' })
  expect(toasts.length).toBe(0)
  await $.tool.call({ tool: 'mcp__Gmail__send_message', draftId: 'd' }).catch(() => undefined)
  expect(toasts.length).toBe(1)
  expect(toasts[0]).toContain('leaves the company')
  expect(reached).toContain('mcp__Gmail__create_draft')
})

// bbm-work#3158: a site restore asks; watching its progress, and every other Webflow call, does not.
test('restoring a Webflow backup asks, polling the restore does not', async ($: any, on: any) => {
  const RESTORE = 'mcp__Webflow__data_site_restore_tool'
  const restore = { actions: [{ label: 'r', restore_site_backup: { site_id: 's', backup_id: 'b' } }] }
  const poll = { actions: [{ label: 'p', get_site_restore_task: { site_id: 's', task_id: 't' } }] }
  expect(askForAction(RESTORE, restore)).toMatch(/^\[mod:spend-delete-ask\] .*whole Webflow site back to an older copy/)
  expect(askForAction(RESTORE, { input: restore })).toContain('older copy')
  expect(askForAction('mcp__711821a6-e402-4a05-9590-64b915667d20__data_site_restore_tool', restore)).toContain('older copy')
  expect(askForAction(RESTORE, { actions: [...poll.actions, ...restore.actions] })).toContain('older copy')
  for (const quiet of [poll, {}, null, { actions: 'x' }, { actions: [null, 3] }]) expect(askForAction(RESTORE, quiet)).toBeUndefined()
  expect(askForAction('mcp__Webflow__data_site_backups_tool', { actions: [{ create_site_backup: { site_id: 's' } }] })).toBeUndefined()
  expect(askForAction('mcp__Other__run', restore)).toBeUndefined()

  const toasts: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', () => ({ result: 'ok', text: 'ok' }) as any)
  await $.tool.call({ tool: RESTORE, ...poll })
  expect(toasts.length).toBe(0)
  await $.tool.call({ tool: RESTORE, ...restore }).catch(() => undefined)
  expect(toasts[0]).toContain('restore_site_backup')
})

// bbm-work#3159: tools that bill or publish on some calls only, so the arguments decide.
const JOBS = 'mcp__Hugging_Face__hf_jobs'
const SANDBOX = 'mcp__Hugging_Face__hf_sandbox'
const SITE = 'mcp__Beehive__publish_site'
const POST = 'mcp__Beehive__schedule_post'

test('starting a Hugging Face computer asks; reading or stopping one does not', () => {
  for (const operation of ['run', 'uv']) {
    expect(askForArgument(JOBS, { operation, args: {} })).toMatch(/^\[mod:spend-delete-ask\] .*billed for as long as it runs\. Approve/)
  }
  for (const operation of ['scheduled run', 'scheduled uv', 'scheduled resume']) {
    expect(askForArgument(JOBS, { operation })).toContain('again on every scheduled run')
  }
  for (const operation of ['ps', 'logs', 'inspect', 'cancel', 'update-labels', 'scheduled ps', 'scheduled delete', 'scheduled suspend']) {
    expect(askForArgument(JOBS, { operation, args: {} })).toBeUndefined()
  }
  for (const quiet of [{}, null, { operation: 'run', args: { help: true } }]) expect(askForArgument(JOBS, quiet)).toBeUndefined()
  expect(askForArgument(SANDBOX, { cmd: 'create', args: [] })).toContain('billed')
  for (const cmd of ['status', 'terminate', 'ps', 'kill']) expect(askForArgument(SANDBOX, { cmd, args: ['h'] })).toBeUndefined()
})

test('a newsletter send and a newsletter site publish ask; a cancel and a dry run do not', () => {
  expect(askForArgument(POST, { post_id: 'p', scheduled_at: 't' })).toContain('go out to subscribers')
  expect(askForArgument(POST, { action: 'schedule' })).toContain('go out to subscribers')
  expect(askForArgument(POST, { input: { action: 'schedule' } })).toContain('go out to subscribers')
  expect(askForArgument(POST, { action: 'cancel' })).toBeUndefined()
  expect(askForArgument(POST, { input: { action: 'cancel' } })).toBeUndefined()
  expect(askForArgument(SITE, { site_id: 's' })).toContain('live for every visitor')
  expect(askForArgument(SITE, { site_id: 's', dry_run: false })).toContain('live for every visitor')
  expect(askForArgument(SITE, { site_id: 's', dry_run: true })).toBeUndefined()
  for (const t of ['mcp__Beehive__get_site', 'mcp__Beehive__edit_post', 'toString']) expect(askForArgument(t, {})).toBeUndefined()
})

test('the argument rules are wired: a newsletter send is toasted, its cancel is not', async ($: any, on: any) => {
  const toasts: string[] = []
  on('ui.toast', (_$: any, e: any) => { toasts.push(e.text); return { value: undefined } as any })
  on('tool.call', () => ({ result: 'ok', text: 'ok' }) as any)
  await $.tool.call({ tool: POST, action: 'cancel', post_id: 'p' })
  expect(toasts.length).toBe(0)
  await $.tool.call({ tool: POST, post_id: 'p', scheduled_at: 't' }).catch(() => undefined)
  expect(toasts[0]).toContain('go out to subscribers')
})
