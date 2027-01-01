# UI checks (Playwright)

Headless Chromium against a running hub. The checks only read: they open
pages, and never press anything that changes the hub.

- `global-setup.ts` logs in once, through the login API, and saves the
  session cookie to `e2e/.auth/admin.json` (gitignored) for every test. It
  posts the credentials rather than typing them into the login page because a
  failed `locator.fill()` prints the value it was filling, which would put the
  password in the log and the trace.
- `smoke.spec.ts` opens every console page and every league page. A page
  fails on a 5xx from the API, an uncaught error or `console.error`, or a
  bounce to `/login`. League pages are screenshotted into `test-results/`.
- `test-leagues.spec.ts` opens the join form as a sysop with one public and
  one test league (#291). It answers the page's reads itself (the sign-in, the
  open leagues, the sysop's applications), so it needs no sysop account and no
  test league on the hub, and it changes nothing there. It checks the frontend
  being served, so for a branch, run it against `pnpm exec vite` from the
  branch: `NOVA_UI_URL=http://localhost:5173`. Vite passes the login through
  to the dev hub.
- `turnaround-race.spec.ts` checks that a league's turnaround chart shows the
  newest answer when an older, slower one lands after it (#397). It answers
  `/turnaround` itself, the first request slowly, and lets the page's other
  reads go to the hub. Like the join form check, run it against the branch's
  `pnpm exec vite`.
- `member-status-race.spec.ts` goes from one league's page to another's in
  the app and checks that a slow member-status answer for the first doesn't
  fill the second's table (#397). It uses the hub's real answers, marked and
  one held back, so it needs two leagues with members.

## Running it on novahub-hl

```sh
cd frontend
infisical-run --path /ci -- pnpm test:ui
```

- `ADMIN_USER` / `ADMIN_PASSWORD` come from Infisical (nova-hub project, dev
  environment, `/ci`). Nothing else holds them.
- `NOVA_UI_URL` picks the hub. It defaults to the dev hub,
  `https://novahub-hl.taild204f.ts.net`.
- First time on a host: `pnpm exec playwright install chromium`. It goes into
  `~/.cache/ms-playwright`. Chromium also needs `libnss3` (and `libnspr4`)
  from the OS.

The tests run against whatever the dev hub is serving, so testing a branch
means putting it on dev first. Agree that with lime: the dev checkout is
shared.
- `dashboard-poll-leak.spec.ts` leaves the dashboard while its first load is
  held back, then runs the page clock past two poll intervals, and checks
  that no further `/dashboard` request goes out (#398). It changes nothing on
  the hub; run it against the branch's `pnpm exec vite`.
- `logout-unrecorded.spec.ts` answers the logout itself, as a hub that could
  not record it (503) and as one that could, and checks the login page warns
  only in the first case (#412). The real session is never ended. Run it
  against the branch's `pnpm exec vite`.
- `dismiss-and-discard.spec.ts` adds a synthetic ignored packet to a league's
  Member Status and a synthetic held packet to an IB league's hub panel, then
  presses Dismiss and Discard (cancelling the confirm once) and checks what is
  sent and that the page reloads (#417). It answers those requests itself, so
  nothing on the hub changes. Run it against the branch's `pnpm exec vite`.
