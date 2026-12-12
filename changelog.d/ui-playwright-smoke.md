### Added
- **Playwright UI checks** (`frontend/e2e`, `pnpm test:ui`). They log in once
  through the API, then require every console page and every league page to
  load without a 5xx, a console error or a bounce to the login page. The
  credentials come from the environment (Infisical's `/ci` on novahub-hl) and
  are never typed into the page, so a failure can't print them.
