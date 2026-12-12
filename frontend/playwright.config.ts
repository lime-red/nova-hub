import { defineConfig, devices } from '@playwright/test'

/**
 * UI checks against a running hub (see e2e/README.md).
 *
 * NOVA_UI_URL is the hub to test; it defaults to the dev hub. The login comes
 * from ADMIN_USER / ADMIN_PASSWORD in the environment, which on novahub-hl
 * infisical-run supplies:
 *
 *   infisical-run --path /ci -- pnpm test:ui
 *
 * The tests only read: they open pages and never press anything that changes
 * the hub.
 */
export const STORAGE_STATE = 'e2e/.auth/admin.json'

export default defineConfig({
  testDir: './e2e',
  globalSetup: './e2e/global-setup.ts',
  outputDir: 'test-results',
  reporter: [['list'], ['html', { open: 'never', outputFolder: 'playwright-report' }]],
  // One hub, one session: run in order so a failure reads as a sequence.
  workers: 1,
  timeout: 30_000,
  use: {
    baseURL: process.env.NOVA_UI_URL || 'https://novahub-hl.taild204f.ts.net',
    storageState: STORAGE_STATE,
    screenshot: 'on',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
