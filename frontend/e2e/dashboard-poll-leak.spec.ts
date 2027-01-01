import { test, expect } from '@playwright/test'

/**
 * Leaving the dashboard before its first load answers starts no poll (#398).
 *
 * The 30-second poll was started after the first load returned, so a page
 * left while that load was slow started a timer nothing would clear, and it
 * polled /dashboard for the rest of the session. Here the first /dashboard
 * answer is held until the page has been left; the clock then runs past two
 * poll intervals and no further /dashboard request may go out.
 */

test('a dashboard left before its first answer polls no more', async ({ page }) => {
  await page.clock.install()
  let release: () => void = () => {}
  const held = new Promise<void>((done) => { release = done })
  let requests = 0
  await page.route('**/management/api/v1/dashboard', async (route) => {
    requests += 1
    if (requests === 1) await held
    await route.continue()
  })

  await page.goto('/')
  await expect.poll(() => requests).toBe(1)
  await page.locator('.nav-link[href="/leagues"]').click()
  await expect(page).toHaveURL(/\/leagues$/)
  // Wait for the held answer itself, however long the hub takes, so the
  // clock only runs once the page has had it (#413 F3).
  const first = page.waitForResponse('**/management/api/v1/dashboard')
  release()
  const answer = await first
  expect(answer.ok()).toBeTruthy()
  await answer.finished()
  await page.waitForTimeout(500)      // the answer lands on a page that has gone

  await page.clock.runFor(65_000)
  await page.waitForTimeout(500)
  expect(requests).toBe(1)
})
