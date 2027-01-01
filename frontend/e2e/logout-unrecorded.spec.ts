import { test, expect } from '@playwright/test'

/**
 * A sign-out the hub could not record says so on the login page (#412 F4).
 *
 * The hub answers such a logout with a 503 that still clears the cookie; the
 * console's other tabs could renew the session back into this browser. The
 * logout is answered here, as the hub would, so the real session is never
 * ended: this browser context's copy of the cookie is the only one cleared.
 */

test('an unrecorded sign-out warns about the other tabs', async ({ page }) => {
  await page.route('**/management/api/v1/auth/logout', (route) => route.fulfill({
    status: 503, contentType: 'application/json',
    headers: { 'set-cookie': 'nova_hub_session=""; Max-Age=0; Path=/' },
    body: JSON.stringify({ detail: 'Signed out here, but the hub could not record it' }),
  }))
  await page.goto('/dashboard')
  await page.getByRole('button', { name: 'Logout' }).click()
  await expect(page).toHaveURL(/\/login\?logout=unrecorded/)
  await expect(page.locator('.alert-error')).toContainText('could not record it')
})

test('a recorded sign-out shows no warning', async ({ page }) => {
  await page.route('**/management/api/v1/auth/logout', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    headers: { 'set-cookie': 'nova_hub_session=""; Max-Age=0; Path=/' },
    body: JSON.stringify({ message: 'Logged out successfully' }),
  }))
  await page.goto('/dashboard')
  await page.getByRole('button', { name: 'Logout' }).click()
  await expect(page).toHaveURL(/\/login$/)
  await expect(page.locator('.alert-error')).toHaveCount(0)
})

test('an unrecorded sign-out that another tab undid still warns, and says so', async ({ page, context }) => {
  // The 503 leaves the cookie in place: the same as another tab's renewal
  // landing before the login page asks who is signed in.
  await page.route('**/management/api/v1/auth/logout', (route) => route.fulfill({
    status: 503, contentType: 'application/json',
    body: JSON.stringify({ detail: 'Signed out here, but the hub could not record it' }),
  }))
  await page.goto('/dashboard')
  await page.getByRole('button', { name: 'Logout' }).click()
  await expect(page).toHaveURL(/\/login\?logout=unrecorded/)
  await expect(page.locator('.alert-error')).toContainText('signed this browser back in')
  expect((await context.cookies()).some((c) => c.name === 'nova_hub_session')).toBe(true)
})
