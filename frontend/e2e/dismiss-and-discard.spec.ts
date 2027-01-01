import { test, expect, type APIRequestContext } from '@playwright/test'

/**
 * An admin dismisses an ignored packet from Member Status, and discards a
 * packet the hub's IB game is holding (#417).
 *
 * The hub's real answers are used, with one synthetic ignored packet (and one
 * synthetic held packet) added. The dismiss and discard requests themselves
 * are answered here, so nothing on the hub changes.
 */

const API = '**/management/api/v1'

async function leagues(request: APIRequestContext) {
  const body = await (await request.get('/management/api/v1/leagues')).json()
  return (body.leagues ?? body) as { id: number; game_type: string }[]
}

test('Dismiss sends the packet id and reloads Member Status', async ({ page, request }) => {
  let league: number | null = null
  for (const l of await leagues(request)) {
    const status = await (await request.get(`/management/api/v1/leagues/${l.id}/member-status`)).json()
    if (status.rows?.some((r: { game: unknown }) => r.game)) { league = l.id; break }
  }
  test.skip(league === null, 'needs a league whose members have a game view on this hub')

  let dismissed = false
  let loads = 0
  await page.route(`${API}/leagues/${league}/member-status`, async (route) => {
    loads++
    const response = await route.fetch()
    const data = await response.json()
    const row = data.rows.find((r: { game: unknown }) => r.game)
    if (!dismissed) {
      row.state = 'packet_ignored'
      row.state_label = 'Hub game ignored a packet from it'
      row.game.ignored = [{ id: 424242, filename: 'TEST0201.417', uploaded_at: null,
                            processed_at: null, run_id: null, duplicate_of: 'TEST0201.416',
                            reason: null, records: [{ type: 'Recon Request', src: 2, dst: 1, size: 2 }] }]
    }
    await route.fulfill({ response, json: data })
  })
  let sent: unknown = null
  await page.route(`${API}/leagues/${league}/ignored/dismiss`, async (route) => {
    sent = route.request().postDataJSON()
    dismissed = true
    await route.fulfill({ json: { dismissed: 1 } })
  })

  await page.goto(`/leagues/${league}`)
  const table = page.locator('.card', { hasText: 'Member Status' })
  await expect(table).toContainText('TEST0201.417')
  const before = loads
  await table.locator('details', { hasText: 'TEST0201.417' })
    .getByRole('button', { name: 'Dismiss', exact: true }).click()
  await expect(table).not.toContainText('TEST0201.417')
  expect(sent).toEqual({ packet_ids: [424242] })
  expect(loads).toBeGreaterThan(before)
})

test('Discard asks first, then removes the held packet and reloads', async ({ page, request }) => {
  const ib = (await leagues(request)).find((l) => l.game_type === 'I')
  test.skip(!ib, 'needs an Immortal Barons league on this hub')
  const state = await (await request.get(`/management/api/v1/leagues/${ib!.id}/ib-game`)).json()
  test.skip(!state.available, "needs the hub's game for that league")

  let discarded = false
  await page.route(`${API}/leagues/${ib!.id}/ib-game`, async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    if (!discarded) {
      data.held = [...data.held, { file: 'L999-2-1-417.brp', reason: 'protocol', arrived: null,
                                   expires: null, from_board: 'Test Board', bbs_index: 2,
                                   type: null, protocol: 99, ruleset: null, version: null }]
    }
    await route.fulfill({ response, json: data })
  })
  let method = ''
  let busy = true   // the first try finds the games running
  await page.route(`${API}/leagues/${ib!.id}/ib-game/held/**`, async (route) => {
    method = route.request().method()
    if (busy) {
      busy = false
      await route.fulfill({ status: 409, json: { detail: "The hub's games are running; try again in a minute" } })
      return
    }
    discarded = true
    await route.fulfill({ json: { file: 'L999-2-1-417.brp', kept_as: '/x' } })
  })
  let statusLoads = 0
  page.on('request', (r) => { if (r.url().includes(`/leagues/${ib!.id}/member-status`)) statusLoads++ })

  await page.goto(`/leagues/${ib!.id}`)
  const row = page.locator('tr', { hasText: 'L999-2-1-417.brp' })
  await expect(row).toBeVisible()

  // Cancelled: nothing is sent.
  page.once('dialog', (d) => d.dismiss())
  await row.getByRole('button', { name: 'Discard' }).click()
  await page.waitForTimeout(300)
  expect(method).toBe('')

  // Refused while the games run: the error shows and the row stays, to try again (#420 F4).
  page.once('dialog', (d) => d.accept())
  await row.getByRole('button', { name: 'Discard' }).click()
  await expect(page.getByRole('alert')).toContainText('try again in a minute')
  await expect(row.getByRole('button', { name: 'Discard' })).toBeEnabled()
  expect(method).toBe('DELETE')

  // Then it goes, and Member Status is read again (#420 F5).
  const before = statusLoads
  page.once('dialog', (d) => d.accept())
  await row.getByRole('button', { name: 'Discard' }).click()
  await expect(page.locator('tr', { hasText: 'L999-2-1-417.brp' })).toHaveCount(0)
  await expect.poll(() => statusLoads).toBeGreaterThan(before)
  await expect(page.getByRole('alert').filter({ hasText: 'try again' })).toHaveCount(0)
})
