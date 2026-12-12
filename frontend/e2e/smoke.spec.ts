import { test, expect, type Page } from '@playwright/test'

/**
 * Every console page loads for a signed-in admin: no 5xx from the API, no
 * uncaught error or console error in the page, and no bounce to /login.
 * Read-only: nothing is clicked.
 */

const PAGES = [
  '/dashboard',
  '/clients',
  '/address-book',
  '/leagues',
  '/processing',
  '/movements',
  '/attacks',
  '/traffic',
  '/alerts',
  '/admin/users',
  '/admin/applications',
  '/admin/images',
  '/admin/audit',
]

/** Collect what went wrong while the page loaded. */
function watch(page: Page) {
  const problems: string[] = []
  page.on('pageerror', (e) => problems.push(`page error: ${e.message}`))
  page.on('console', (m) => {
    if (m.type() === 'error') problems.push(`console: ${m.text()}`)
  })
  page.on('response', (r) => {
    if (r.status() >= 500) problems.push(`${r.status()} ${r.request().method()} ${r.url()}`)
  })
  return problems
}

async function visit(page: Page, path: string) {
  const problems = watch(page)
  await page.goto(path)
  await page.waitForLoadState('networkidle')
  expect(new URL(page.url()).pathname, 'bounced to login').not.toBe('/login')
  expect(problems, `problems on ${path}`).toEqual([])
}

for (const path of PAGES) {
  test(`page ${path}`, async ({ page }) => {
    await visit(page, path)
  })
}

test('every league page', async ({ page, request }) => {
  const res = await request.get('/management/api/v1/leagues')
  expect(res.ok(), `league list: ${res.status()}`).toBeTruthy()
  const leagues: { id: number }[] = await res.json()
  expect(leagues.length).toBeGreaterThan(0)
  for (const league of leagues) {
    await test.step(`league ${league.id}`, async () => {
      await visit(page, `/leagues/${league.id}`)
      await page.screenshot({
        path: test.info().outputPath(`league-${league.id}.png`),
        fullPage: true,
      })
    })
  }
})
