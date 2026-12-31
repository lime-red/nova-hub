import { test, expect, type Page } from '@playwright/test'

/**
 * A league page shows its own members' status, not the last league's (#397).
 *
 * Since #369 the hub answers member-status requests in parallel. Going from
 * league A to league B on the same page, A's slower answer used to land last
 * and fill B's table. The hub's real answers are used, with each league's
 * board names marked, and A's held back. Nothing is pressed.
 */

const API = '**/management/api/v1'

/** Go to `path` inside the app, as the browser's history does, so Vue keeps
 * the page and only its route changes. */
async function spaNavigate(page: Page, path: string) {
  await page.evaluate((to) => {
    const state = { ...(history.state ?? {}), back: location.pathname, current: to,
                    forward: null, replaced: false,
                    position: ((history.state?.position as number) ?? 0) + 1 }
    history.pushState(state, '', to)
    dispatchEvent(new PopStateEvent('popstate', { state }))
  }, path)
}

test('a slow answer for the last league does not fill the next one', async ({ page, request }) => {
  const body = await (await request.get('/management/api/v1/leagues')).json()
  const all = (body.leagues ?? body) as { id: number }[]
  const withRows: number[] = []
  for (const l of all) {
    const status = await (await request.get(`/management/api/v1/leagues/${l.id}/member-status`)).json()
    if (status.rows?.length) withRows.push(l.id)
    if (withRows.length === 2) break
  }
  test.skip(withRows.length < 2, 'needs two leagues with members on this hub')
  const [a, b] = withRows

  for (const [id, mark, delay] of [[a, 'FROM-A', 2500], [b, 'FROM-B', 0]] as const) {
    await page.route(`${API}/leagues/${id}/member-status`, async (route) => {
      const response = await route.fetch()
      const data = await response.json()
      for (const row of data.rows) row.bbs_name = `${mark} ${row.bbs_name}`
      if (delay) await new Promise((done) => setTimeout(done, delay))
      await route.fulfill({ response, json: data })
    })
  }

  const asked = page.waitForRequest((r) => r.url().includes(`/leagues/${a}/member-status`))
  await page.goto(`/leagues/${a}`)
  await asked
  await spaNavigate(page, `/leagues/${b}`)

  const table = page.locator('.card', { hasText: 'Member Status' })
  await expect(table).toContainText('FROM-B')
  await page.waitForTimeout(3000)   // A's answer has landed by now
  await expect(table).toContainText('FROM-B')
  await expect(table).not.toContainText('FROM-A')
})
