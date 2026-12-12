import { request, type FullConfig } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { dirname } from 'node:path'

/**
 * Log in once and save the session cookie for every test.
 *
 * This posts to the login API rather than typing into the login page: a
 * failed locator.fill() prints the value it was filling, which would put the
 * password in the log and the trace. The credentials come from the
 * environment only, nothing here prints them, and the saved session is
 * gitignored.
 */
export default async function globalSetup(config: FullConfig) {
  const { baseURL, storageState } = config.projects[0].use
  const username = process.env.ADMIN_USER
  const password = process.env.ADMIN_PASSWORD
  if (!username || !password) {
    throw new Error(
      'ADMIN_USER and ADMIN_PASSWORD must be set; run under ' +
        '`infisical-run --path /ci -- pnpm test:ui`',
    )
  }

  const ctx = await request.newContext({ baseURL })
  try {
    const res = await ctx.post('/management/api/v1/auth/login', {
      data: { username, password },
    })
    if (!res.ok()) {
      throw new Error(`login to ${baseURL} answered ${res.status()}`)
    }
    mkdirSync(dirname(storageState as string), { recursive: true })
    await ctx.storageState({ path: storageState as string })
  } finally {
    await ctx.dispose()
  }
}
