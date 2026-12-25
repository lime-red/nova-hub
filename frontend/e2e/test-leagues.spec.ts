import { test, expect, type Page } from '@playwright/test'

/**
 * The join form with one public league and one test league (#291).
 *
 * The form is a sysop's page, and the hub under test may have no test league,
 * so the page's reads are answered here: who is signed in (a sysop), the
 * leagues open to join, and the sysop's applications (none). Nothing goes to
 * the hub's data and nothing is pressed.
 */

const API = '**/management/api/v1'

async function asSysopWithLeagues(page: Page) {
  const json = (body: unknown) => ({ status: 200, contentType: 'application/json',
                                     body: JSON.stringify(body) })
  await page.route(`${API}/auth/me`, (r) =>
    r.fulfill(json({ id: 9999, username: 'ui-check', is_admin: false, owned_clients: [] })))
  await page.route(`${API}/applications/leagues`, (r) =>
    // The hub sends test leagues last; the page keeps that order.
    r.fulfill(json([
      { id: 1, full_id: '015B', name: 'Public BRE', game: 'BRE', test: false },
      { id: 2, full_id: '900B', name: 'Rig BRE', game: 'BRE', test: true },
    ])))
  await page.route(`${API}/applications/mine`, (r) => r.fulfill(json([])))
}

test('the join form labels the test league and leaves the public one plain', async ({ page }) => {
  await asSysopWithLeagues(page)
  await page.goto('/join')
  const choices = page.locator('label.league')
  await expect(choices).toHaveCount(2)

  const [publicLeague, testLeague] = [choices.nth(0), choices.nth(1)]
  await expect(publicLeague).toContainText('015B')
  await expect(publicLeague).not.toContainText('Test')
  await expect(testLeague).toContainText('900B')
  await expect(testLeague.locator('.badge')).toHaveText('Test')
  await expect(testLeague).toContainText('For testing. It may be reset without notice.')

  // Still a choice like any other, and not chosen for the sysop.
  await expect(testLeague.locator('input[type=checkbox]')).toBeEnabled()
  await expect(testLeague.locator('input[type=checkbox]')).not.toBeChecked()

  await page.screenshot({ path: test.info().outputPath('join-test-league.png'), fullPage: true })
})
