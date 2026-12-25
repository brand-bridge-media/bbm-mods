import { test, expect, mock } from 'claude-code/testing'

import { unknownPublish } from '../hooks/register'

// bbm-work#3158 (2026-12-25): Webflow moved publishing into data_publish_tool and split its read and write tools. The
// guard matched only data_cms_tool, data_sites_tool and data_pages_tool, so a live publish through the new tool passed
// unseen. Action names and shapes below are the connector's own schemas, read on 2026-12-25.
const PUBLISH = 'mcp__Webflow__data_publish_tool'
const UUID_PUBLISH = 'mcp__711821a6-e402-4a05-9590-64b915667d20__data_publish_tool'
const SITE = '5e93308a06600f304cd7d4d7'
const BRANDS = '65fa33419d90d967c68a0965'
const BLOG = '65fa33419d90d967c68a0964'
const B1 = 'bbbbbbbbbbbbbbbbbbbbbbb1'

function world(on: any, allow = true) {
  const w = { reached: [] as any[], toasts: [] as string[] }
  mock.clock(on, { now: Date.parse('2026-12-25T12:00:00Z') })
  on('ui.toast', (_$: any, e: any) => { w.toasts.push(e.text); return { value: undefined } as any })
  on('process.run', () => ({
    value: { exitCode: 0, stderr: '', stdout: JSON.stringify({ allow, receipts: [{ collection: 'Brands', id: B1, verdict: allow ? 'PASS' : 'BLOCK', reason: 'r' }] }) },
  }) as any)
  on('tool.check', () => ({ decision: 'allow' }) as any)
  on('tool.call', (_$: any, e: any) => { w.reached.push(e); return { result: 'ok', text: '{"publishedItemIds":["x"]}' } as any })
  return w
}

const LIVE: Record<string, object> = {
  'the whole site': { publish_site: { site_id: SITE, customDomains: ['www.livingcozy.com'] } },
  'one page': { publish_site: { site_id: SITE, pageId: '63c720f9347c2139b248e552' } },
  'an article': { publish_collection_items: { collection_id: BLOG, request: { items: [{ id: B1 }] } } },
  'a page branch': { publish_branch: { site_id: SITE, branch_id: 'b' } },
}
for (const [what, action] of Object.entries(LIVE)) {
  test(`data_publish_tool: publishing ${what} is refused, and Webflow is never reached`, async ($: any, on: any) => {
    const w = world(on)
    for (const tool of [PUBLISH, UUID_PUBLISH]) {
      const r: any = await $.tool.call({ tool, actions: [{ label: 'p', ...action }] })
      expect(r.deny).toMatch(/^\[mod:refresh-run-guard\] .*human click/)
      const c: any = await $.tool.check({ tool, input: { actions: [{ label: 'p', ...action }] } })
      expect(c.decision).toBe('deny')
    }
    expect(w.reached.length).toBe(0)
    expect(w.toasts.length > 0).toBe(true)
  })
}

test('data_publish_tool: the staging-only publish passes (LC-2751), with the wait-for-the-stamp note', async ($: any, on: any) => {
  const w = world(on)
  const r: any = await $.tool.call({ tool: PUBLISH, actions: [{ label: 's', publish_site: { site_id: SITE, publishToWebflowSubdomain: true } }] })
  expect(r.deny).toBeUndefined()
  expect(JSON.stringify(r.context)).toContain('Staging-only publish allowed')
  expect(w.reached.length).toBe(1)
})

const brandPublish = { tool: PUBLISH, actions: [{ label: 'p', publish_collection_items: { collection_id: BRANDS, request: { items: [{ id: B1 }] } } }] }
test('data_publish_tool: a Brands item goes out on a readiness PASS (LC-2297)', async ($: any, on: any) => {
  const w = world(on, true)
  const r: any = await $.tool.call(brandPublish)
  expect(r.deny).toBeUndefined()
  expect(w.reached.length).toBe(1)
})
test('data_publish_tool: a Brands item with a BLOCK stays unpublished', async ($: any, on: any) => {
  const w = world(on, false)
  const r: any = await $.tool.call(brandPublish)
  expect(r.deny).toContain('BLOCK Brands')
  expect(w.reached.length).toBe(0)
})

test('the read and write splits are judged: known actions pass, an unknown one is refused', async ($: any, on: any) => {
  const w = world(on)
  const call = async (tool: string, action: object) => ((await $.tool.call({ tool: `mcp__Webflow__${tool}`, actions: [{ label: 'x', ...action }] })) as any).deny
  for (const [tool, action] of [
    ['data_sites_read_tool', { get_site: { site_id: SITE } }],
    ['data_sites_read_tool', { list_sites: {} }],
    ['data_pages_read_tool', { list_folders: { site_id: SITE } }],
    ['data_pages_read_tool', { get_branch_task_status: { site_id: SITE, task_id: 't' } }],
    ['data_pages_read_tool', { query_pages_schema_markup: { site_id: SITE, pages: [{ id: 'p' }] } }],
    ['data_pages_write_tool', { update_page_settings: { page_id: 'p', title: 't' } }],
    ['data_publish_tool', { unpublish_collection_items: { collection_id: BLOG, request: { items: [{ id: B1 }] } } }],
  ] as const) expect(await call(tool, action)).toBeUndefined()
  expect(w.reached.length).toBe(7)
  expect(await call('data_pages_write_tool', { teleport_page: {} })).toContain('unrecognized Webflow action')
  expect(w.reached.length).toBe(7)
})

test('no-slug rule: an update carrying a slug is refused for items and pages; a create is not', async ($: any, on: any) => {
  const w = world(on)
  const call = async (tool: string, action: object) => ((await $.tool.call({ tool: `mcp__Webflow__${tool}`, actions: [action] })) as any).deny
  const item = (fieldData: object) => ({ collection_id: BRANDS, request: { items: [{ id: B1, fieldData }] } })
  expect(await call('data_cms_tool', { update_collection_items: item({ name: 'N', slug: 's' }) })).toContain('item update carries')
  expect(await call('data_pages_write_tool', { update_page_settings: { page_id: 'p', slug: 's' } })).toContain('page update carries')
  expect(await call('data_pages_tool', { bulk_update_pages: { site_id: SITE, pages: [{ id: 'p' }, { id: 'q', slug: 's' }] } })).toContain('page update carries')
  expect(w.reached.length).toBe(0)
  const chk: any = await $.tool.check({ tool: 'mcp__Webflow__data_cms_tool', input: { actions: [{ update_collection_items: item({ slug: 's' }) }] } })
  expect(chk.decision).toBe('deny')

  expect(await call('data_cms_tool', { update_collection_items: item({ name: 'N' }) })).toBeUndefined()
  expect(await call('data_cms_tool', { create_collection_items: { collection_id: BRANDS, request: { items: [{ fieldData: { name: 'N', slug: 'n' } }] } } })).toBeUndefined()
  expect(await call('data_pages_write_tool', { create_page: { site_id: SITE, title: 't', slug: 's' } })).toBeUndefined()
  // a slug used to FIND an item is a read
  expect(await call('data_cms_tool', { list_collection_items: { collection_id: BRANDS, request: { slug: 's' } } })).toBeUndefined()
})

test('rule 7: a publish through a Webflow tool the guard does not know is refused, whatever the tool is called', async ($: any, on: any) => {
  const w = world(on)
  const call = async (tool: string, input: object) => ((await $.tool.call({ tool, ...input })) as any).deny
  for (const tool of ['mcp__Webflow__data_release_tool', 'mcp__711821a6-e402-4a05-9590-64b915667d20__data_release_tool', 'mcp__Webflow__designer_tool']) {
    expect(await call(tool, { actions: [{ label: 'x', publish_site: { site_id: SITE } }] })).toContain('does not know (publish_site)')
  }
  expect(await call('mcp__Webflow__publish_site', { site_id: SITE })).toContain('does not know (publish_site)')
  expect(w.reached.length).toBe(0)
  // everything else is none of this rule's business
  for (const [tool, input] of [
    ['mcp__Webflow__data_assets_tool', { actions: [{ list_assets: { site_id: SITE } }] }],
    ['mcp__Webflow__data_element_builder', { actions: [{ build: {} }] }],
    ['mcp__Webflow__ask_webflow_ai', { message: 'how do I publish_site?' }],
    ['mcp__Webflow__webflow_guide_tool', {}],
    ['mcp__Webflow__data_release_tool', { actions: [{ list_published_versions: {} }, { unpublish_x: {} }] }],
    ['mcp__Beehive__publish_site', { id: 'p' }],
    ['mcp__Roominate__publish_to_store', {}],
  ] as const) expect(await call(tool, input)).toBeUndefined()
  expect(w.reached.length).toBe(7)
})

test('unknownPublish reads the tool name and the actions, in both envelopes', () => {
  expect(unknownPublish('mcp__Webflow__data_x_tool', { input: { actions: [{ publish_item: {} }] } })).toBe('publish_item')
  expect(unknownPublish('mcp__Webflow__unpublish_tool', {})).toBeNull()
  expect(unknownPublish('mcp__Webflow__get_publish_status', null)).toBeNull()
})
