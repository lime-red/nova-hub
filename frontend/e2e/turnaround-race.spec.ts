import { test, expect } from '@playwright/test'

/**
 * The turnaround chart shows the answer to the newest question (#397 F3).
 *
 * Since #369 the hub answers turnaround requests in parallel, so a slow first
 * request (the default measure) can arrive after the one that replaced it.
 * The page's other reads go to the hub; only /turnaround is answered here,
 * the first slowly. Nothing is pressed but the measure picker.
 */

const API = '**/management/api/v1'

test('a slow earlier turnaround answer does not replace a newer one', async ({ page, request }) => {
  const leagues = await (await request.get('/management/api/v1/leagues')).json()
  const league = (leagues.leagues ?? leagues).find(
    (l: { game_type?: string }) => l.game_type !== 'I')
  test.skip(!league, 'no BRE or FE league on this hub')

  const answer = (measure: string, name: string) => ({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      league_id: league.id, measure, measure_label: measure, days: 30,
      ceiling_minutes: 4320,
      series: [{ bbs_index: 2, bbs_name: name, n: 1, median: 60, dropped: 0,
                 days: [{ date: new Date().toISOString().slice(0, 10),
                          median: 60, min: 60, max: 60, n: 1 }] }],
    }),
  })
  await page.route(`${API}/leagues/*/turnaround*`, async (route) => {
    const measure = new URL(route.request().url()).searchParams.get('measure') ?? ''
    if (measure === 'journey') {
      await new Promise((done) => setTimeout(done, 2000))
      await route.fulfill(answer(measure, 'SLOW-JOURNEY'))
    } else {
      await route.fulfill(answer(measure, 'FAST-PICKUP'))
    }
  })

  await page.goto(`/leagues/${league.id}`)
  await page.getByLabel('Measure').selectOption('pickup')
  const table = page.locator('.turnaround-table')
  await expect(table).toContainText('FAST-PICKUP')
  await page.waitForTimeout(2500)   // the journey answer has landed by now
  await expect(table).toContainText('FAST-PICKUP')
  await expect(table).not.toContainText('SLOW-JOURNEY')
})
