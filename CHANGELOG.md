# Changelog

All notable changes to Nova Hub will be documented in this file.

Changes not yet released are in [`changelog.d/`](changelog.d/), one file
per change; a release gathers them here.

## [Unreleased]

## [0.17.0] - 2027-01-01

### Added
- **A live-rig dispatch takes `select` and `client`** (#282). `select` (a
  pytest `-k` expression) reruns one scenario; `client` picks the nova-client
  branch, tag or commit. `nightly.sh` refuses either outside a narrow pattern.
  A selection that no part holds fails the run, as does a client that can't be
  checked out, and a targeted run's release job is named "IB release
  (targeted)": it isn't the release's deploy gate.
  Dispatching the workflow on a branch is now the documented way to rig-test a
  PR, instead of ssh.
- **A failed rig run keeps its transcripts** (#282), in
  `/srv/novatest/logs/runs/<run number>/<part>/attempt.*/` for 30 days, with
  the scenarios' hubs' own transcripts, so the next run or a rerun no longer
  overwrites them before anyone reads them.
- **`deploy/check-logs.sh`, the post-deploy log check** (#283). It counts the
  hub's error lines since a time and shows the last of them, on the host
  or run over ssh from a checkout. An inline `journalctl … | grep ERROR…` typed
  over ssh put the pattern into tailscaled's log of the command line, so every
  production deploy set off a false "novahub-vtr error" alert. `deploy.sh` and
  the README now name the script as the check.
- **A league can be marked as a test league** (#291). An admin ticks "Test
  league" in the league's Edit dialog; every league starts public, and the
  migration leaves existing ones public. On the join form, and on a BBS's
  "Ask to join more leagues", a test league carries a "Test" label and the line
  "For testing. It may be reset without notice.", and comes after the public
  leagues. It can still be chosen. The admin reviewing an application sees the
  label on each test league it asks for. Run `alembic upgrade head`
  (revision `b5d2e8f41c93`) before starting this release.
- **The hub keeps a copy of an Immortal Barons upload it refuses with 409**
  (#296), so a name collision can be diffed against the hub's own copy. Each
  is kept under `packets/refused/<league>/<board>/` beside a record (name,
  boards, client, address, both sizes and sha256s, the row it collided with).
  The same bytes again only bump the record's count and last-seen time. At
  most 50 different bodies are kept per league and board; they go with
  `packet_retention_days`, and with retention off nothing is kept. The client
  still gets its 409, whatever happens to the copy.
- **The hub has an icon** (#304): lime's NovaHub starburst, as `favicon.ico`
  (16, 32 and 48 px), `favicon.svg` (which follows the browser's light or dark
  scheme) and a 180 px `apple-touch-icon.png`, linked from the console's
  `index.html`. The hub serves these three names from the root of the build
  before the SPA catch-all, from a fixed list, so `/favicon.ico` no longer
  answers with `index.html`. Any other path still gets the SPA, and a missing
  icon is a 404.
- **Download a golden image from the Game Images page** (#361). It's admin
  only, like the rest of the page, because a BRE or FE image carries the
  game's registration keys. The hub checks the image against its manifest
  first, sends the same `.tar.gz` that make_golden.py writes and Upload takes
  in, and records each download in the audit log.
- **The hub says when its own BRE or FE threw a packet away as a duplicate**
  (#402). Both games skip a file whose 12-byte header they have already seen,
  and two boards that write a packet in the same second write the same header.
  After each run the hub matches the game's transcript against the files it was
  given and marks the one it ignored, and the file read in its place.
  - Member Status: a new state, "Hub game ignored a packet from it", names the
    packet and what it was taken for, with an expandable list of the records
    it held. It shows for 7 days.
  - Attacks and traffic: anything that reached the hub only in that packet
    shows as ignored by the hub game, not as delivered or awaiting pickup.
  - The migration adds three nullable columns to `packets`.
- **The hub says when its own Immortal Barons refused a packet from a board**
  (#407). Member Status shows "Hub game refused a packet from it" with IB's own
  reason, and an expandable list of what the packet held (its sections and how
  many entries each had, never a message's text), as it does for a BRE or FE
  duplicate (#402). The refused packet is also marked on Traffic and Attacks.
  The usual cause is a board renamed in the hub but not in its own config. A
  new nullable column, `packets.game_ignored_reason`, holds the reason: run
  `alembic upgrade head`.

### Changed
- **The nightly live rig runs as three jobs: IB release, BRE and Falcon's Eye,
  and IB trunk** (#306). Each passes or fails on its own, so IB trunk failing no
  longer marks the IB release failed. The release job runs first and ends with
  the build it played, as `IB release immortal-barons 0.3.1 (e5abb98)`.
  `tests/live/run.sh --part ib-release|ib-trunk|games` plays one part by hand;
  without it, a run plays all three as before.
- **The nightly live rig's log shows what it is doing as it goes** (#306).
  `nightly.sh` runs pytest with `-v` and live logging. It names each scenario
  as it starts, streams the hub's own log lines (batches, packets, game runs)
  while it plays, and lists the 15 slowest scenarios at the end. Before, with
  `-q`, the Actions log showed nothing for half an hour, until a full row of
  dots was done.
- **The hub runs on Python 3.14, pinned in `.python-version`** (#314).
  `requires-python` is `>=3.14`, and CI, the playbook and `uv sync` all take the
  pin, so a bare `uv sync` can no longer pick uv's newest Python. Production
  (3.13) and dev (3.12) each get a new venv on their next deploy: the dry run
  says "rebuilds the venv", and goes ahead with `NOVA_HUB_ALLOW_VENV_LOSSES=1`.
- **deploy.sh's dry run reads the target's `.python-version`** (#314), so it
  sees a Python change coming instead of judging on uv's newest.
- **`deploy.sh --here` stops before building the venv afresh** (#314): a new
  venv keeps nothing uv.lock lacks, which on dev is the telemetry wrapper (#213).
- **Under systemd the hub's log lines carry their syslog priority** (#323).
  Errors are priority err in the journal, warnings warning, and each line of a
  traceback too, so `journalctl -u nova-hub -p err` lists them with no text
  matching. uvicorn's own lines get the same treatment. `deploy/check-logs.sh`
  counts an entry at err or worse as well as the words it matched before,
  reading each entry's priority and message together (`-o json`, so it needs
  python3 on the host).
  Outside the journal (a terminal, a file, the tests) nothing changes.
- **The league page's information panel is tidier** (#333):
  - **Hub's board** shows just `1 RELAY` or `1`, with an ⓘ that explains what it means.
  - **The nodelist** opens a modal. It shows when the nodelist was written and
    its text in a scrollable box, with Download and (for admins) Regenerate,
    which reloads the text.
  - **The Coordinator key** opens a modal with the whole key and the command a
    board without a client uses to record it.
  - **Run Preflight** has a tooltip saying it only reads, and is safe on a
    league under way.
- **Migration `e9c4b7a2d815`** adds three indexes:
  `ix_processing_run_files_league_type`, `ix_packets_league_source_uploaded`
  and `ix_packets_league_dest_uploaded`. Each is created only if it's missing,
  followed by a bounded `ANALYZE`.
- **CI cancels a PR's superseded test run** (common/homelab#66). A new push to
  a PR cancels that PR's `tests` run still queued or running, so a burst of
  rebases costs the one shared runner one run. Runs on `main`, releases and the
  live rig are never cancelled.

### Fixed
- **The new-league rig scenario tells which side lost node 02's IP message**
  (#280). It reads the records of node 02's packet as sent and of the hub's
  packet for node 03, and names both when node 03 misses an item. If node 02's
  packet holds no message, the scenario has the game pack what it still holds
  (OUTBOUND) and sends that too, failing as a game-side loss if there is none.
- **The multi-day rig scenarios retry a game day whose run never reached
  maintenance** (#281). Now and then a dated BRE run prints its start-up and
  nothing more. `rig.node.maintain()` runs it once more, as `force_packet`
  already did for REQUEST and OUTBOUND, and fails with both transcripts' tails
  if it still did nothing.
- **Cancelling a live-rig run no longer starts its later parts** (#310). The
  games and IB-trunk jobs ran under `if: always()`, which runs after a Cancel
  too. So cancelling stopped the part under way, then started the next one. They
  now run under `!cancelled()`: after a pass or a failure, but not after a
  Cancel.
- **A live-rig run can be cancelled** (#310). Cancelling the workflow used to
  leave pytest and the games playing on under sudo, holding the rig lock, and
  the job stuck as running. The rig lock now stops the whole run when the shell
  that started it is killed, its sudo is killed, or a TERM, INT or HUP reaches
  it, and frees the lock.
- **The BRE emission-schedule rig tests require every game day to reach
  maintenance** (#321). A dud run on a day meant to be silent wrote no packet
  and passed for a silent day. Those runs now go through `rig.node.maintain()`,
  which retries once and otherwise fails. FE's runs are unchanged: the
  maintenance markers were read from BRE transcripts only.
- **An application for a league with no free BBS index** opens again. The review
  leaves that league's index empty for the admin to settle, instead of failing
  to load, which had also blocked rejecting the application or granting its
  other leagues (#324).
- **League Status no longer warns about boards whose only difference is a
  newer game protocol** (#344). An IB rules fingerprint is computed per
  protocol, so right after a game update a board and the hub can differ with
  the same settings. When the two sides state different protocols, the board
  now shows "Updated; waiting for the hub's next packet" instead of a
  warning. A real mismatch is now labelled "Ruleset differs from the
  league's", and its detail gives both fingerprints and says this is normal
  for a short time after an update or a rules change. Rows gain `protocol`
  and `hub_protocol`.
- **On 31 December, League Status no longer says no board has sent a recon**
  (#363). BRE and FE write that day's date in BBSINFO as `01/00/<next year>`.
  The hub couldn't read day 00, so it showed every BRE and FE board as "Hub
  game has not heard from it". Day 00 of a month now reads as the day before
  its first.
- **The Clients list no longer takes 30 seconds** (#363). On prod it
  took about 30 s, and because the request ran on the event loop, every other
  request (the clients' polls included) waited behind it. It now runs in the
  thread pool and reads the BBSINFO and ROUTEINFO listings and the hub's IB
  games once rather than once per client. Its counts and last-packet times now
  come from indexes alone.
- **The dashboard, a league's member status and turnaround, a client's league
  status, and the processing runs list no longer hold up every other request**
  (#369). They were `async def` handlers doing blocking database work on the
  event loop, so boards' polls waited behind them. They now run in the thread
  pool, at most four at a time so polls always find a database connection.
  Each reads from one snapshot, begun before the user's access is read, so the
  rows and what the user may see agree. The Clients list (#365) takes the same
  path. The pages that show these reads (the dashboard, the Clients list, the
  runs, member and league status, turnaround) keep only their newest answer.
- **Run Preflight on a league whose game setup failed** now explains that the
  setup has to succeed first, and the button is disabled in that state, instead
  of the request failing with a server error (#370).
- **Edit League no longer tells an Immortal Barons league that it needs a hub
  FidoNet address** (#372). For IB the field says it's optional, and that the
  roster shows a dash in its place when it's empty.
- **Approving an application no longer grants the hub's own BBS index**
  (#374). A board granted `[hub] bbs_index` was left out of the generated
  nodelist without a word. Approval now refuses it, and the review never
  suggests it, including for a board that already held it in another league.
  Adding or editing a member on the league page refuses it too.
- **A hub whose `[hub] bbs_index` isn't 1 is the same board everywhere** (#378,
  #379). League Status and member watching read it as hex, so a hub on 10 took
  board 16 for itself and stopped watching that member; packet routing, the
  sequence check and the attack and traffic traces compared the raw setting
  against hex packet names. All now read it as the nodelist generator does
  (decimal), and compare packets on its hex form. The league page's routing
  preview shows the hub's real node number instead of always 1.
- **One recon dated day 00 of January in year 1 no longer loses a board's whole
  BBSINFO listing** (#385).
- **A failed config validation stops a deploy** (#382). `deploy.sh` piped
  `run.py --validate` into `tail`, whose exit status hid the failure, so a dev
  deploy restarted and a pinned one said "Deployed".
- **A pinned deploy that stopped partway can be run again** (#381). The
  checkout comes before the venv, frontend, migrations and validation, so a
  rerun used to see HEAD at the target and say "Nothing to do". The script now
  records the commit only once every step has passed
  (`~/deploy-deployed-commit.txt`), and a rerun at a checked-out but unfinished
  target does every step again, keeping the rollback commit it had.
- **Retrying a deploy names the right backup and rollback commit** (#381). An
  attempt that has started changing the hub leaves a pending record in the data
  folder. Until a deploy finishes, every attempt keeps its rollback commit.
  Before migrations a retry takes a fresh backup, since the running hub kept
  taking writes. After them it keeps the backup from before migrating, never
  prunes it, and stops if `config.toml` now names another database.
- **A BRE or FE reset that starts the game on 31 Dec no longer fails its
  read-back** (#383). The editor shows that day as "01/00/<next year>", and the
  hub now reads day 00 as the day before the 1st, as it does for recon since
  #364. A Game Start dated that way also decodes its start and join dates
  instead of dropping them.
- **Two more readers take a hub on an index other than 1 for the right board**
  (#388, #389). The attack journeys trusted coordinator-only records from
  member 16 instead of from a hub on 10, and the dashboard's activity feed
  showed that hub's packets as uploads. Both now compare packet names with the
  index in hex, as #378 did for the rest.
- **A deploy can rebuild a venv that has lost its interpreter** (#390).
  `deploy.sh` read `config.toml` and backed up the database with
  `.venv/bin/python`, so after a rebuild cut short every retry stopped before uv
  could rebuild the venv. Until the sync it now uses the venv's Python if it
  runs, else the one uv finds for the pin, else the host's `python3`, and stops
  with nothing changed if none has `tomllib` and `sqlite3`.

## [0.16.0] - 2026-12-17

### Added
- **IB: mark the hub's board as a relay** (#243). A new per-league setting
  writes the hub's roster line as `1 RELAY`. Players then see the hub's board
  only in Travel Times, not as an empty planet in the planet list, scores or
  diplomacy, and the hub's game takes no realms. The league stays a mesh. It
  is on for a new IB league; existing leagues start off. If the hub's board
  has realms, the league page names them and warns that a relay shuts them
  out. Changing the setting rewrites the roster, which the hub's game
  broadcasts on its next run. On the league page, IB leagues show "Hub's
  Board" in place of "Hub Routes Mail", which IB's roster never used. Needs
  migration `a4e7c19d2b56`.
- **Send a recon request now** (#265). BRE and FE league pages have a
  `Send now` button beside Recon Request (admins only). The hub's game asks
  every board for a Recon Update straight away, whether or not the timed
  request is on, and the timer keeps its own schedule. API:
  `POST /management/api/v1/leagues/{id}/recon-request`.

### Changed
- **IB League Coordinator: a protocol update now goes hub first** (#270). While
  the league is frozen, the panel lists the steps in order: update the hub's
  game, then each board, then thaw. It shows the hub's own game version and
  protocol. A board updated before the hub is marked `ahead of hub`, with the
  new version its held packets state, and a board still on an older version
  than the hub's game is marked `to update`.
- **"Quiet since" reads `no report yet`** instead of "not yet", which read as
  "not yet updated".
- **Dependency updates** (#279): FastAPI 0.168.1, uvicorn 0.57.0, bcrypt 5,
  aiofiles 25 and pytest 9 on the Python side; pinia 4 (with
  `@vue/devtools-api` 8), `@vitejs/plugin-vue` 6 and Node 26 for the
  frontend. bcrypt 5 refuses passwords over 72 bytes, which the hub already
  refused when a password is set, so nothing changes for sign-in.
- **Turnaround chart: samples over 3 days, not 14, are left off the chart**
  and counted in the table's column, now headed `>3 days` instead of
  "Over 14.0 days". Turnaround is normally minutes to a day, so anything
  longer is a board that was off. A game-cycle gap that began before the
  chosen window is now found too, so it's counted rather than missed.

## [0.15.0] - 2026-12-12

### Added
- **Timed recon request for BRE and FE leagues** (#185). It's off by default.
  Turn it on in the league's edit form ("Ask every board for a recon on a
  timer") and set a period: 6 hours by default, from half an hour to a week.
  When the request is due, the hub's game runs `REQUEST`, then a processing
  run of its own sends every board a Recon Request. Each board answers with a
  Recon Update at its next maintenance, so BBSINFO and the Turnaround chart's
  game cycle hear from quiet boards too. The league page shows the period and
  when the last request went out. The time of the last request is kept in the
  database, so restarting the hub doesn't send an extra one. Needs migration
  `b3f9e2a71c58`.
- **Turnaround chart on BRE and FE league pages** (#185). One line per board:
  the daily median, in minutes, over the last 7/30/90/180 days. Pick a board
  to see its daily min–max band. A table gives each board's median and sample
  count. There are three measures:
  - **Op and attack turnaround**: send at the hub to result at the hub,
    credited to the target board.
  - **Game cycle**: the gap between a board's Recon Updates reaching the hub's
    game.
  - **Pickup delay**: how long a packet waits at the hub before its board takes
    it.

  Samples over 14 days (a board that was off) are counted, not plotted. API:
  `GET /management/api/v1/leagues/{id}/turnaround?measure=journey|cycle|pickup&days=N`.
- **League Status flags a board that sends mail around the hub** (#242). In a
  league the hub routes (`1 HOST ...`), a board whose route to another member
  skips the hub now shows "Sends mail around the hub". The flag comes from the
  hub game's ROUTEINFO (`3->6` where every other board says `2->1->6`) or from
  packets the board sent straight to another member in the last 7 days. The
  detail names the route and the newest such packet. member_watch logs it as
  `Member status: ... is routes_around_hub`, which the existing log alert
  matches. A board's own `route.cfg` or nodes file causes this; the hub still
  delivers the mail. Prod's 015F board 3 did it from 2026-10-31 until its
  sysop fixed the board's routing in December.
- **Playwright UI checks** (`frontend/e2e`, `pnpm test:ui`). They log in once
  through the API, then require every console page and every league page to
  load without a 5xx, a console error or a bounce to the login page. The
  credentials come from the environment (Infisical's `/ci` on novahub-hl) and
  are never typed into the page, so a failure can't print them.

### Changed
- **A release's frontend is built by CI, and `deploy.sh <tag>` fetches it**
  (#227). novahub-vtr's 458 MB ran out of memory type-checking the frontend
  during the v0.14.0 deploy.
  - A tag push builds and type-checks the frontend in CI (now the `release`
    workflow's `frontend` job, below), then publishes it to gitea's package
    registry as `nova-hub-frontend/<tag>`, with a SHA-256 and the commit it
    was built from.
  - A pinned deploy downloads and checks that build before anything moves.
    It stops, having changed nothing, if the build is missing, fails its
    checksum or was built from another commit.
  - `NOVA_HUB_BUILD_FRONTEND=1` builds on the host instead. `--ref` and
    `--here` still build locally.
- **A release tag is gated on its tests, and its notes publish themselves**
  (#239, #238). Pushing `vX.Y.Z` now runs a single `release` workflow, which
  replaces `frontend-dist`:
  - **gate**: checks the tag is on main and matches `backend/core/version.py`
    and `frontend/package.json`, then waits for `tests / unit` and
    `tests / frontend` to pass on its commit (`deploy/ci/gate.py`).
  - **frontend**: builds and publishes the SPA, as before, but only once the
    gate is open. A failing tag gets no build, and `deploy.sh` won't deploy
    a tag without one.
  - **notes**: `tools/release.sh` publishes the changelog section on gitea and
    GitHub. It now uses GitHub's API with `GH_TOKEN` instead of `gh`, waits
    for the push mirror to carry the tag, and reports each side's refusal.
- **The hub refuses to start on a database that is behind its code** (#247).
  The log line says to run `alembic upgrade head`. Before, code pulled
  without its migration started normally and then returned 500s on whichever
  pages touched the new tables. A database that is *ahead* of the code, as
  after rolling back to an older tag, is logged as an error but the hub still
  starts. It also refuses a database with no migration history, which nearly
  always means `[database] path` points at the wrong place, and it refuses
  when the check itself fails. `deploy.sh` already migrates before the
  restart, so a normal deploy is unaffected.
- **Passphrases are accepted** (#248). Passwords no longer need a capital, a
  lower-case letter and a digit. As NIST SP 800-63B recommends, the rule is
  now length: at least `[security] min_password_length` characters, 12 by
  default, and up to bcrypt's 72 bytes. A password containing the username
  (four letters or more) or made of fewer than five different characters is
  still refused. The add-user form says so.

### Fixed
- **A failed frontend build no longer leaves the hub with no UI** (#227).
  `deploy.sh` deleted `dist` before building. Every mode now readies the new
  one beside the tree and swaps it in only once it is complete.
- **`tools/release.sh` says why gitea refused a release** (#234). A token
  without `write:repository`, or a bad one, used to end the script silently,
  after the GitHub release, with no gitea release made. It now prints gitea's
  message and the scope the token needs, and exits 1.
- **Nodelist rows no longer hold an older nodelist** (#245). When a nodelist
  was republished, the board's existing row kept the blob it held from before
  nodelists were served from disk. On prod that was an old `1 HOST 2 3 4`
  under the current file's size and checksum. Boards always downloaded the
  right file, but anything reading the row saw the wrong one. Republishing
  now clears the blob, and migration `c7d1e5f83a20` clears the ones already
  there. A new league's setup no longer takes a nodelist for a canary packet.
- **Packets uploaded during a game reset or a new league's setup are
  processed as soon as it finishes** (#251). Before, the processing pass they
  asked for was dropped while the reset held the lock, so they waited for
  the next upload.

## [0.14.0] - 2026-12-07

### Changed
- **FastAPI 0.165 and Starlette 1.10** (#187, Renovate #182). The API specs in
  `docs/` gain the `ctx` and `input` fields of a validation error.
- **The league page shows a reset while it runs** (#188). Before, its Hub's Game
  card showed only "Waiting for its first reset" or "Ready", however a reset
  was going.
  - A badge says a reset, rules change, freeze, thaw or setup is under way.
  - The card shows the reset's steps as they run, with a link to the Game
    reset page.
  - The page notices one started elsewhere within 15 s.
  - When it ends, the page reloads the game, the reset history and the members.
- **The hub deletes delivered Immortal Barons packet rows**, not just their
  files, after the new `[processing] packet_retention_days` (default 14)
  (#210).
  - An IB league writes a row per board for every broadcast; on prod that was
    451k of the 478k packet rows after 40 days.
  - A row still waiting for its board is kept however old, and so is any row
    that an attack or traffic sighting, a realm name or a game's settings point
    at.
  - IB packet files now age out on the same window instead of `retention_days`.
  - On a copy of prod's database, the first pass deletes 268k rows in 7 s. A
    VACUUM afterwards (`purge_retention.py --vacuum`) takes the file from
    412 MB to 198 MB.
- **Old processing runs are kept as daily counts** (#223). A run older than the
  new `[processing] run_history_days` (default 90) is counted into
  `processing_run_days` and then deleted.
  - There is one row per day for the hub and one per league the run worked on.
  - The Processing page says how many runs in its window are counted by day only.
  - The league page's run count includes them.
  - Movement items outlive their run, unlinked.
  - Packets forget the run.
  - A run that a game reset points at is kept.
- **Generated-file rows go once retention has dropped their bodies** (#223),
  at `retention_days`. Until now the row stayed for good, saying only a name
  and a size: about 950 more a day.
- **A processing run records which leagues it worked on** (#223), in
  `processing_run_leagues`. A sysop's view of runs, the runs list's league
  column and the league page's count used to read this from the run's packets
  and file rows, which retention now deletes first. Migration `d8a2f4b61c37`
  fills it in for past runs from those same packets and file rows.
- On a copy of prod's database, the migration takes 2 s, and the first pass
  rolls up 13,918 runs and deletes 205,792 file rows in 14 s. A VACUUM
  afterwards takes the file to 166 MB, down from 198 MB with #222 alone.
- **`nova_hub_manage_node: false` hands Node.js and pnpm to the fleet**
  (lime/ansible#19), like `nova_hub_manage_caddy` and `nova_hub_manage_dosemu`.
  The fleet's nodesource role installs the same NodeSource 22 line and a
  pinned `/usr/bin/pnpm` on all three nova hosts. `frontend/package.json` now
  names `pnpm@10.28.0` as its `packageManager`, the version both pin.

### Fixed
- **The hub no longer reads whole tables as Immortal Barons packets pile up**
  (#186). On 2026-12-06 prod spent about 85% of its time waiting on the disk:
  processing runs had grown from 2 s to 40 s, and clients waited up to a minute
  per request. Three new indexes on `packets` cover the per-board packet lookup
  behind every download, each processing run's unprocessed packets, and the
  league status page's per-board history. League pages are 10x faster on a
  copy of prod's database.
- **The hub keeps SQLite's query-planner statistics current** (#186). It runs a
  bounded `ANALYZE` at startup and daily, after the retention pass. Without statistics SQLite
  had picked the wrong index for the per-board lookup. Migration
  `c5e1a7d39f24` runs it once as well.
- **A BRE or FE reset no longer hangs on "league-wide reset?"** (#201). dosemu
  sometimes swallows the key that answers it, as it does a lone ESC, and RESET
  then waited until the job gave up and restored the game ("the game didn't
  exit after the league-wide question"). The hub now presses again until the
  game says it has been reset, up to six times. New-league setup and image
  trials answer the same question the same way.
- **A member's Immortal Barons broadcast no longer stays in `packets/outbound`
  for ever** (#210). Retention kept any file that an undelivered row named, and
  the hub's own row for a broadcast is never downloaded, because the hub's game
  takes its copy from inbound. So every file a member broadcast was kept.
- **`deploy.sh` says which tool is missing** (#212). With no pnpm or uv found it
  exited 1 with no message; it now stops with `STOP: no pnpm on this host`.
- **`deploy.sh --here` no longer removes packages the lock lacks** (#215). On
  novahub-hl that took out the DataTruss telemetry wrapper the hub's unit
  starts from, so the next restart failed. Dev's venv is now synced without
  removing anything, and lists what is kept that `uv.lock` doesn't have.

### Security
- **A link the hub builds no longer depends on Starlette to refuse a malformed
  `Host` header** (#187). Starlette 1.x replaces such a header with the
  server's own address, so a claim, re-link or sign-in link would have carried
  `127.0.0.1:8000`; the hub now reads the header as sent and answers 400.
- **The check that every Management API route needs a session or is listed as
  public sees the routes again** (#187). FastAPI 0.165 holds included routers
  as one entry, so the check found no routes and passed on nothing; it now
  walks them as served and fails if it finds fewer than 80.

## [0.13.1] - 2026-11-12

### Added
- **IB 0.2.9's Full Bank Start and Starting Regions on the reset form.** Both
  can be set in a reset or a rules change. While either is off its default, the
  draft warns until Minimum Game Version is 0.2.9 or later, because a board on
  0.2.8 ignores them, plays different rules and has its packets held.

### Changed
- **`deploy.sh` is the same on every host** (#126). It works from the service
  user's home (`~/nova-hub`, `~/nova-data`) instead of assuming
  `/home/novahub`, finds the database where `config.toml` says, and no longer
  needs the `sqlite3` command.
  - It now syncs the venv from `uv.lock` (`uv sync --frozen --no-dev`), so a
    deploy no longer needs a separate package step. Before anything moves, a
    dry run against the target's lock stops the deploy if the venv would lose a
    package, go back a version, or be rebuilt;
    `NOVA_HUB_ALLOW_VENV_LOSSES=1` lets an intended one through.
  - `deploy.sh --ref <branch|commit>` pins a hub to something that is not a tag,
    for the standing test hub.
  - `deploy.sh --here` is for dev: it builds the tree as it is (venv with the
    dev tools, frontend, migrations), backs up the database first, and restarts
    the hub's user unit.
  - A pinned deploy refuses to run from inside the tree it is about to check
    out. The playbook puts the copy at `~/deploy.sh`.
- **Changelog entries are fragments in `changelog.d/`**, one file per change,
  so open PRs no longer conflict in CHANGELOG.md. `tools/changelog.py release
  <version>` gathers them into CHANGELOG.md in the release commit.
- **`run.py --diff-template` shows the code's default** for every key a config
  leaves out, beside the template's value, and marks any key where the two
  disagree. A test now holds the template to the code's defaults, so leaving a
  shared key out always means what the template says.
- **A LeagueConfig without these two fields reads as their defaults** (off,
  15), which is what IB omits them for. A reset's read-back now notices a
  Coordinator too old to apply a Starting Regions it was asked for.
- `tests/fixtures/ib_packet_shape.txt` is IB v0.2.9's packet shape, which also
  catches up on the fields v0.2.8 changed.

### Removed
- **The rig's viewer hub, `tests/live/serve.py`** (#126). The standing test hub
  on novatest-hl (`https://novatest-hl.<tailnet>.ts.net`) replaces it.

### Fixed
- **A league's Scores no longer show `SCORES.ANS`** (#127). The league page
  showed it as a ninth tab, "Scores", alongside the eight rankings.
- **An IB league's freeze, thaw and rules orders no longer tell you each
  member's game "resets"** when it downloads its packet: the note now says it
  freezes, thaws or takes up the new rules.
- **An IB board on v0.2.8 or later no longer reads as below the league's
  minimum version.** Those builds state their commit beside the version
  ("0.2.8 (0d0e41e)"), which the hub read as 0.2.0.
- **The Members count for a reset or order is the number of boards, not
  packets.** An IB thaw writes several packets for each member, so a
  four-member league showed "0 of 40 have it". Each member is now one row,
  showing its packet count, and has the order once it has downloaded all of
  them.

## [0.13.0] - 2026-11-05

### Added
- **Processing Runs: filters, paging and tiles** (#125). Filter by window,
  league, status, or runs with problems (failed, or packets left unconsumed or
  quarantined); Load more pages back through history without the pages
  shifting as new runs arrive. Tiles count the window's runs by outcome, and
  clicking one shows those runs. Unconsumed and quarantined packets are flagged
  on each row, and each league links to its page.
- **One filter bar for Processing Runs, Movements and Attacks** (#125): the
  window, then the league, then the page's own filters, in the same place on
  each. Filters are kept in the address, so Back keeps them and a filtered view
  can be linked. A league page links to its runs, movements and attacks.
- **`run.py --diff-template`** lists what a hub's `config.toml` sets
  differently from `config.toml.example`, apart from the keys meant to differ
  per host (where it listens and keeps its files, who it is, its secrets,
  sign-in and alerting): values that differ, keys left to the code's default,
  and keys the template does not know. Exits 1 if there are any, and never
  prints a secret. It keeps dev and test configured as production is (#126).
- **Golden images.** A golden image is a clean, finished install of one game
  version, made by `make_golden.py` from your own copy of the game: the donor's
  league taken out (bbs.cfg, nodes file, the coordinator key, which RESET
  makes anew for each league, DATA/, BULLETIN/, NETMAIL/ and the rest), GAME/ regenerated with `-Y`, and a copy RESET as a throwaway league to
  show it makes a game. It travels as a `.tar.gz` with a manifest of every file
  and folder. New leagues' games are made from these, and so is every install
  on the rig.
- **A Game Images page** (admin) lists the hub's images and the leagues made
  from each, and takes new ones by upload, from a file dropped into
  `[games] images`, or fetched from `[games] image_url` with the login in
  `[games] image_credentials` (netrc format, readable by the hub's user only).
  Every file is checked against the manifest before the hub keeps an image;
  Check re-runs that, and an image no league uses can be deleted.

- **New League** (admin, on the Leagues page) sets up a league and the hub's
  game for it with no shell, config edit or restart. Set Up makes the league,
  disabled, and its game from a golden image: copied in as `B016` (and so on)
  in `[games] root`, its bbs.cfg written for the league, a nodelist with the
  hub alone put in it, and preflight run. For Immortal Barons it makes the
  Coordinator's data folder, its board key and Coordinator key. The game is
  then *installed*, and nothing runs in it: a packet for it waits, and no
  schedule touches it. A setup that fails removes the folder it made and can
  be tried again, or the league deleted. A number need only be new for its
  game: 016B and 016F may both exist, as 015B, 015F and 015I do.
- **A new league's first reset** is sent from Game Reset as any other, with
  settings the admin chose, so no defaults reach the league's history. It has
  no backup (the image is its way back). Its run after the reset is a canary
  run: a packet of every other league of the same game sits in the new game's
  INBOUND, and the run passes only if the game left every one alone, wrote
  nothing under another league's number, and changed no other league's files.
  Then preflight in full. All well, and the game is *ready*; anything wrong,
  and it is made again from its image and stays installed, the settings back
  in the draft.
- A league with a game of the hub's can be enabled only once that game is
  ready and passed its latest preflight.
- **A league's page shows its current scores** (BRE and FE): the newest copy
  of each score file the hub's game wrote, players and boards by score, net
  worth, land and density, with when it was made and a link to the run that
  made it. The news files are left out (#127).

### Changed
- **The deploy playbook builds a hub exactly as production runs one** (#126).
  The venv is synced from `uv.lock` (`uv sync --frozen --no-dev`), the
  frontend installs with `--frozen-lockfile` under a pinned pnpm
  (`nova_hub_pnpm_version`, 10.28.0), and `nova_hub_version` checks out a tag,
  branch or commit. On a host whose fleet roles own them, `nova_hub_manage_caddy`
  and `nova_hub_manage_dosemu` hand Caddy and dosemu2 over; dosemu2 is
  installed `present`, never `latest`. A fresh config gets a generated JWT
  secret in place of the placeholder (a real one is never rotated), and the
  first admin's generated password goes to `~novahub/admin-password` (0600)
  instead of the play's output. The repo default is now gitea.
- A nodelist can be the hub alone, "1 HOST" naming no one (or for IB a roster
  of the hub alone): a new league's game starts with one, and RESET,
  PLANETARY and IB's -league-reset and -maint all take it. Generate Nodelist
  no longer refuses a league with no members.
- The Leagues page's Add League, which made a league with no game, is now
  New League.
- A league can't be deleted while its game is being set up or reset.
- Deleting a league archives the hub's game for it, in
  `<data_dir>/league_archives/<015B>-<time>/`: the game folder as
  `game.tar.gz` and the league's reset backups beside it. The folder then
  leaves `[games] root`, so the number can be set up again; before, it was
  left there. If the archive can't be written, nothing is deleted.
- An image may no longer hold a link, or a file or folder its manifest does
  not list; preflight and the import both refuse one. Image manifests list
  folders too, so a missing empty folder is caught.
- A client's onboarding steps are named for what the BBS does: Credentials
  collected, nova-client connected, First packet. Each says what it is
  waiting for; signing in to the console never moved a client on, though
  "First sign-in" read as if it did (#122).

### Fixed
- A league, client or processing run page no longer shows the one you were
  on before while its own loads, nor opens that one's Edit form (#124).

## [0.12.0] - 2026-11-03

### Added
- **Immortal Barons leagues have a reset form**, like BRE's and FE's: every
  league rule in the Coordinator's config.json, with IB's own limits and the
  help from IB's own config editor. IB has no editor to drive, so PERFORM
  RESET writes the rules into config.json and orders `-league-reset`, then
  checks the signed rules and reset order the game wrote against the draft.
  Anything wrong, and the packets are removed and the game put back from the
  backup. A Start Date is the reset's own date: every board resets now, and
  no game day begins until then. Money Cap is left out, since IB fixed it at 2.
- **An Immortal Barons league's rules can change without a reset.** APPLY
  RULES NOW on the reset form writes the draft's rules into config.json and
  runs `-league-config`, which signs and broadcasts them; the game in progress
  carries on under them. Current rules fills the form from the rules the hub's
  game last sent. Checked and put back as a reset is.
- **Freeze and thaw an Immortal Barons league from its league page**, for an
  update every board must make together. The freeze stops play everywhere
  with a message for callers; each board's quiet report shows as it comes in,
  with the version it now runs, so you can tell when to thaw. Freezes and
  thaws are listed in the reset history and run as a reset does: lock,
  backup, the game's own command, its signed order checked, put back if not.
- **An IB league page shows what the hub knows as League Coordinator**:
  each board's version, rules fingerprint, last packet accepted and round
  trip; and the packets the hub is holding, why (protocol, rules, signature)
  and when they are deleted unread. Read from the Coordinator game's files,
  as Andy's sysop panel reads them. The hub plays no part in the game, so its
  own board, and the panel's list of the board's own strikes in flight, are
  left out.
- **League Status has three new IB states**: *held*, when the hub is
  holding the board's packets (with the notice it bounced to the board);
  *below minimum*, against the league's MinBoardVersion; and *playing by
  other rules*, when the board's rules fingerprint is not the league's. The
  board's round trip is shown with the game's view.
- **Copy as TSV** on the League Status table and the League Coordinator tables.
- **Each league's game is in the database, not config.toml.** A league's
  game is a folder in `[games] root`, named for the league (B015, F015,
  I015), and a league_games row; its folders, DOS path and commands follow
  from that and the game. An Immortal Barons league runs the binary of an
  image in `[games] images` (`game_image.py` imports one and moves a league
  to it, taking effect at the next run).
- **Preflight checks every league's game** at startup, from `run.py
  --validate`, and with Run Preflight on the league page: that its folders are
  no other league's, its bbs.cfg names this league, the hub's address and (BRE,
  FE) its own INBOUND in 8.3 names, its nodes file matches the members, and its
  image matches its manifest. A failure is shown on the league page and
  alerted; it does not stop the hub.
- **A run quarantines files a game wrote that are not its league's**:
  another league's packets or nodelist go to `<data_dir>/quarantine/<run>/`,
  the run is failed and counts them, and an alert names them. They were
  routed (and could create a league) before.
- The league page shows the hub's game: its folder, its state, whether the
  schedule runs it, the image it runs, and the last preflight.

### Changed
- **Upgrading: config.toml's `[dosemu.<league>.<game>]` and `[ib.<league>]`
  sections are refused at startup.** With the hub stopped, run `alembic
  upgrade head`, then `migrate_league_games.py` (a dry run) and
  `migrate_league_games.py --apply`. It moves each game to `[games] root`,
  points its bbs.cfg (and an IB game's config.json) at the new place, writes
  the rows and `[games]`, and runs preflight, undoing everything if any step
  fails; `league-games-undo.sh` beside config.toml undoes it afterwards. A
  section with a command or folder other than the game's own is refused, not
  converted.
- A league's game runs only when the league is active: an inactive league's
  packets wait. Processing used to run them anyway.
- An IB board on a version unlike the hub's is no longer "out of date": any
  version from the league's minimum up may play. BRE and FE are unchanged.
- An IB attack whose target's packets the hub holds for their protocol
  is shown with its lost-forces timer paused, not overdue, as a board on the
  hub's build pauses it (IB #190); one still running shows its days left.
- The Coordinator's settings that IB has and BRE doesn't (Game Length, Idle
  Days, Planetary Tax and the rest) are stored under the form's ids, not IB's
  names. Rows already stored take the new ids on the next run that
  broadcasts the rules.

## [0.11.0] - 2026-10-31

### Added
- **Immortal Barons attacks and traffic are followed through the hub**, as
  BRE's are: attack journeys with the MIT judgement, ops, trade deals, recon,
  Spy Guys, messages and the Annihilator in the traffic view, the
  Coordinator's settings, and resets in the reset history. Every IB action
  carries its board's number for it, so results join their sends exactly. An
  admin can reveal an IB attack's forces, or an op's or trade's contents; a
  message's text is never revealed. IB counts its lost-forces wait from the
  day after the launch, and a LostForcesDays of 0 never gives up.
- **Attacks and traffic name the realms involved**, as the hub knew them when
  it read the packet: an old attack keeps naming whoever held the letter then,
  not whoever took it after a reset. BRE names come from each planet's Recon
  Update; IB packets name realms outright. Not backfilled: packets read before
  this release show letters only.
- **Falcon's Eye attacks and traffic are followed through the hub**, as BRE's
  are. FE packets are read with FE's own record names, from FE.EXE's table
  (FE's container is BRE's), and its war records were mapped by playing a war
  on a two-board rig league and checked against production's 015F traffic.
  Attacks join their results by the ID each carries, with the MIT judgement on
  FE's default of 10 days for lost attacks (FE's settings aren't read yet).
  Spells, trade deals (which FE players can accept or reject) and messages
  are in the traffic view, counties are named from their boards' Recon
  Updates, and an admin can reveal an attack's forces, objective and what a
  win took, or a trade's or spell's contents. A message's text is never
  revealed.
- **League Status on each client's page**, replacing League Memberships: per
  league, when the client last polled it, what is waiting for it (and since
  when), its last download and upload, and what the hub's copy of the game
  says about the board -- its BBSINFO line and ROUTEINFO for BRE and FE, its
  last TimeCheck answer for IB. Each row has a state: never polled, offline,
  stopped polling, packets piling up, game silent, out of date, or OK; a
  league the client polls without being a member shows too. The league page
  has the same table for its members (a sysop sees only the game's view of
  BBSes they do not own), and the Clients list marks a BBS with a league
  needing attention. Polls are recorded from this release on: until then
  every league reads "never polled".

### Changed
- BRE's record 0x10 is named "Global Reset", as BRE.EXE names it ("Game
  Start" was inferred), and 0x16 Packet Data and 0x19 Nodelist are named.

### Upgrading
- One migration (`a9d4e2f7c815`): realm-name columns on `attack_sightings`
  and `traffic_sightings`, and a `realm_names` table. `attack_sightings` is
  rebuilt, as SQLite needs to make its letters nullable and its IDs longer
  (production's is a few thousand rows).
- One migration (`c4e8a1f2b6d3`): a `client_league_polls` table and
  `clients.last_user_agent`. Nothing to backfill.

## [0.10.1] - 2026-10-30

### Fixed
- **A league can be deleted again (#129).** Since 0.12.0 every league has a
  row for the hub's game, and BRE leagues have realm names; the delete left
  both behind, so it failed with `FOREIGN KEY constraint failed`. Both go now.
  The game's folder stays on disk. The test seeds every table that names a
  league, so a table added later can't be missed the same way.
- **A long sync is processed in one run, not one per packet (#130).** The hub
  waited `settle_seconds` before its first run only; a pass that found new
  uploads went straight round again and took the one or two that had come
  meanwhile. One board's 556 uploads made 129 runs, and every Immortal Barons
  run writes packets for each board, so the league got 908 extra packets.
  Every pass now waits until uploads have been quiet for `settle_seconds`, but
  no more than the new `[processing] settle_max_seconds` (60) in all, so a
  stream that never stops is still processed.
- **A nodelist can be generated from the league page.** The Nodelist row has a
  Generate button (admins), which says what was written and any warning, such
  as the hub's game not being given it. Before, the only way was the API's
  `POST /leagues/{id}/generate-nodelist`, though an approval's warning sent
  the admin to the league page for it.
- **Changing who is in a league regenerates its nodelist.** Adding, editing
  and removing a member, and setting the hub's address or Hub Routes Mail,
  now regenerate it, as an approval and a processing run already did. A league
  built by hand, with no packets yet, otherwise had none: a processing run
  regenerates only the leagues it processed.
- **Approving into an Immortal Barons league writes the IB roster.** The
  approval regenerated every league's nodelist with the BRE/FE generator, so
  an IB league would have got BRE's layout under the IB name, without the
  board keys. It now asks each league's game, as Generate Nodelist does.

### Changed
- **The live rig:** `test_multi_day`'s below-the-minimum-sample scenario plays
  on until the route really is noisy, instead of failing on days when the
  game's emission happened to give a regular stride (#108). A new IB scenario
  rolls a game day over while barons are in the game (#109).

## [0.10.0] - 2026-10-30

### Security
- **A member can no longer speak for the coordinator.** League settings and
  the reset history came from any uploaded packet's Configupdate or Game
  Start, so a member could rewrite what the hub shows of a league. Those two
  records are now believed only from the hub's own packets (source = the
  hub's index), and any other record only when its sender is the board that
  uploaded it. The hub relays other boards' records, so its own packets are
  exempt. Refused records are logged and skipped; the packet still routes. (#88)
- **The BRE parser has size limits.** A record may decompress to 16 KB and a
  packet to 1 MB; past that the packet is undecodable, as a bad one already
  was. The largest real record is 2.7 KB. Before, a 60 KB upload could expand
  to gigabytes in memory, even with a bad CRC. (#88)
- Damaged numbers and dates in a record (a short Real, a date past year
  9999, a loss that isn't a fraction) read as unknown or undecodable rather
  than raising. A reveal of a damaged record gives 422, not 500, and reveals
  read only records whose CRC checks. (#88)
- **A service token is no longer a session.** Both are signed with the same
  key, and the claim page's optional sign-in didn't check which kind it had,
  so a BBS whose client ID matched a sysop's username could act as that sysop
  there. (#87)
- **X-Forwarded-For/-Host/-Proto are believed only from the reverse proxy**
  (`[security] trusted_proxies`, default the loopback addresses), and the
  address used is the one the proxy appended. Before, any client could pick
  the address the rate limiter, the audit log and claim links saw. Behind
  Caddy as deployed this wasn't reachable; on a hub serving directly it was.
  The limiter also forgets addresses that went quiet. (#87)
- **Sign-in redirects stay on the hub** even when the path hides a tab or
  newline, which browsers drop to make `//elsewhere`. (#87)
- A transcript or score file that can't be converted to HTML is shown
  escaped, not as raw HTML; the converter's failures and hangs (20s) now count
  as failures. (#87)
- A join application is refused if a field holds a newline or control
  character: approval copies them into nodes.dat. Config files the hub writes
  escape control characters, and a BBS name can't close the PowerShell
  file's comment or its quotes (including typographic ones). (#87)
- An unknown BBS or username takes as long to refuse as a wrong secret, and
  input bcrypt refuses counts as a failed attempt rather than an error. (#87)

### Added
- **Immortal Barons leagues** (game letter `I`), from andy5995's PR. IB is a
  native Go binary, so it gets its own game provider rather than the BRE/FE
  code paths (#100):
  - The hub is the league's Coordinator, node 1, and runs IB natively
    (`[ib.<league>]` in config.toml; logs in `logs/native/`). A run that
    exits non-zero still delivers what IB wrote and is marked failed.
  - A broadcast (destination 00) is a row per receiving board. A re-upload of
    the same bytes is the same packet; a different file under a used name is
    a 409. The hub never renames or overwrites an IB packet, since IB reads
    only `*.brp` and would miss an FTN-style `.br1`.
  - Generate Nodelist writes the roster, with each board's signing key as the
    optional seventh line, to the hub's IB and publishes it to members as
    `IBNODES.<league>`. A member's key is set on the league page.
  - No sequence-gap checks, and no reset editor (404). IB packet names never
    repeat, so their files expire after `retention_days`, like logs.
  - The Coordinator's public key, which every member needs before it will
    accept the league's signed rules and roster, is served to members at
    `GET /service/api/v1/leagues/<id>I/coordinator-key`, read from the hub
    game's `coord.pub`. The league page shows it, or why there is none.
    IB will not take the key from a packet; this is the client's own
    authenticated connection instead.
- **Disable an account** without deleting it (Admin > Users > Edit). A
  disabled account can't sign in by either route, and its session stops
  working. Password sign-in now records the last sign-in, as the provider
  route did. (#87)
- **The token endpoint speaks more OAuth2.** The response carries
  `expires_in` (seconds) and `Cache-Control: no-store`, and a client may send
  its id and secret as HTTP Basic instead of in the form (RFC 6749 2.3.1),
  as stock OAuth2 libraries do. Sending both, or neither, is a 400; it was a
  422 for neither. (#89)
- The Service API spec says what its binary endpoints carry: an
  `application/octet-stream` body on upload, bytes from a packet or
  nodelist download, and the nodelist's 304 and conditional headers. (#89)
- League ids in Service API paths may use a lowercase game letter (`555b`). (#89)

### Changed
- The per-game work (processing, outbound collection, nodelists, client
  config) moved from `ProcessingService` into game providers,
  `backend/services/providers/`. BRE and FE behave as before. (#100)
- **The database enforces its references.** SQLite ignores foreign keys
  unless asked on every connection, so every reference and `ON DELETE` in the
  schema was decoration. The hub's engine now turns them on, runs in WAL mode
  (client polls no longer wait on a processing run's writes) and waits up to
  30 s for a lock rather than failing. (#91)
- `deploy/nova-hub.service.j2` adds `NoNewPrivileges`, `PrivateTmp`,
  `ProtectSystem=full` and `UMask=0077`, and `deploy.sh` makes its database
  backup readable by the hub's user only. The unit file is installed by the
  playbook, not `deploy.sh`, so a running hub keeps its unit until that is
  re-run or the file is copied by hand. (#92)

### Fixed
- **Every stored time is UTC.** Packet download, processing, alert resolution
  and the dashboard's stats used the host's local clock while everything else
  used UTC. On a host outside UTC that shifted run durations, the MIT
  window's checks and the reset confirmation window. Every hub host so far
  runs in UTC, so no stored data is affected. (#89)
- `received_at` and `retrieved_at` in the Service API's packet list end in
  `Z`, as the spec's `date-time` promises. (#89)
- A run's duration is never negative and counts past a day. (#89)
- **Deleting a league left rows behind**: its attack and traffic sightings,
  game settings, resets and run items, all pointing at a league that was
  gone. With foreign keys on, the delete would have failed outright. It now
  clears every table that names the league, and a run that also carried
  another league's packets leaves those packets in place. (#91)
- League creation and deletion are in the audit log. (#91)
- A new league's number must be three digits; anything else made a league
  no packet could be addressed to. (#91)
- `reset_database.py` stamps the new database at the current migration, so
  the next `alembic upgrade head` doesn't replay them all. (#91)
- **The dashboard's 24-hour cards always said 0.** Packets and processing
  runs in the last day are now counted (for a sysop, their own). (#92)
- **A league's "processed" and "runs" counts always said 0.** They counted a
  flag only nodelists ever set and a run column no run fills in. They now
  count packets with a processed time, and the runs that moved or made
  something for the league. Processing sets the flag from now on. (#92)
- The activity chart is one query, not one an hour (168 for the week), and
  the activity feed no longer looks up clients a packet at a time. It also
  reads the hub's index from the config rather than assuming `01`. (#92)
- `run.py --config` passes the file on to the app it starts; processing
  re-reads that file each batch, not whatever `config.toml` is in the
  working directory. (#92)
- `purge_retention.py` reaches the dosemu transcripts on disk, as the
  hub's own daily pass does, and reports them. (#92)
- `/health` gives 503 when the database fails, and no longer returns the
  error text to an unauthenticated caller. (#92)
- Signing out reloads the page, so nothing the last session loaded is still
  in memory for the next person to sign in. Form errors that FastAPI reports
  as a list read as sentences in every view. (#92)
- **A packet uploaded while processing ran waited for the next upload.**
  The hub has no poll loop, and a trigger during a run was dropped, so the
  last packet of a sync could sit in inbound for a day. The run now goes
  round again when it finishes. (#90)
- **A dosemu run that timed out kept running.** The timeout stopped waiting
  but killed nothing, so a hung game held its folder (and `inuse.flg`)
  against the next run. A timeout now kills script, dosemu and everything
  they started, including a process that ignores the hangup or has been
  orphaned. (#90)
- **An upload retried after a dropped connection made a second packet.**
  The same name and bytes within a day now answer with the packet the hub
  already has. (#90)
- Uploads no longer create a league for any number a client names: an
  unknown league is a 404, and a disabled one, which is never processed, a
  403. A bad `Content-Length` is a 400, not a 500, and a body is refused as
  soon as it passes the size limit rather than after it is all read. (#90)
- An uploaded packet records which client sent it (`source_client_id`). (#90)
- A member not yet given a board index gets a 403, or an empty list, not a
  500. (#90)
- With sequence alerts enabled, a gap on a route that had wrapped was
  resolved as "received" the moment it was raised, by the same number from
  the time before. Resolution now matches the time round too. (#90)
- Resolving or reopening an alert by hand now updates what the validator
  reads, so a hand-resolved alert is no longer resolved again over the top. (#90)
- A file in a game's outbound folder that isn't a packet is passed over
  with a warning rather than logged as an error. (#90)
- A reset's restore swaps the folders by rename, so there is never a moment
  with no game folder, and it refuses links out of the folder. (#90)

### Removed
- The outbound folder watcher. It ran at every start, but in three months
  of production it registered nothing: the hub's game writes packets only
  during processing runs, which collect them themselves. `watchdog` is no
  longer a dependency. (#90)

### Upgrading
- One migration (`f1c6b2a8d407`) adds `league_memberships.board_key`;
  nothing is rebuilt. (#100)
- One migration (`e7a2c4d9b153`), indexes only, so no table is rebuilt: the
  client poll's index, the run lookups, and unique indexes for one league
  per number and game, one membership per BBS per league, and one reset
  under way at a time. It also clears two packets' references to processing
  runs that no longer exist. Rehearsed on a copy of production: under a
  second, both ways, and `foreign_key_check` is clean afterwards. (#91)
- WAL keeps `nova-hub.db-wal` and `nova-hub.db-shm` beside the database.
  Back up with `sqlite3 nova-hub.db ".backup <copy>"`, as `deploy.sh`
  does; a plain copy of `nova-hub.db` alone can miss recent writes. (#91)

## [0.9.0] - 2026-10-19

### Added
- **Sysops rotate their own BBS's secret.** Regenerate Secret on the client
  page is no longer admin-only: a BBS's owners have it too. It offers to keep
  the old secret working for 24 hours (the API takes up to 72), so the node
  isn't cut off before its config is edited, or to stop it now. Stopping it
  now also ends the access tokens already issued, which otherwise live 24
  hours: the usual reason to rotate in a hurry is a secret that got out. The
  client page says until when the old secret works, and the audit log
  records which was chosen. A claim link's new secret stops the old one the
  same way.

### Upgrading
- One migration (`d4f1b7c2e980`): three nullable columns on `clients`.
- Access tokens issued before this release have no issue time, so the first
  rotation that stops a BBS's old secret ends them too, as intended.
- Correct the stored Movements: `.venv/bin/python reparse_movements.py` shows
  what it would change; run it again with `--apply`.

### Fixed
- **Movements named boards that don't exist** (1->31194, 1->683 on prod).
  The game paints its transcript as a screen: it wrote a destination, then
  jumped the cursor to repaint another record, and dropping that jump joined
  the two numbers. It could as easily have made a believable wrong node. A
  cursor move now ends the line, and cursor-forward is a space, which also
  recovers records the parser used to miss. `reparse_movements.py` rewrites
  the rows of every run whose transcript is still held (dry run unless
  `--apply`); in older runs a node over 255 becomes unknown, shown as `?`.
- **Movements showed a league's name without its game**, so a BRE and an FE
  league of the same name looked alike in the table and the filter. It now
  reads "015B League 015", as Attacks and Traffic do.

### Changed
- The Game reset page no longer explains the editor's league-wide question.
  The hub always answers yes, and anyone on the page is there for exactly
  that, so the game's help for it said nothing useful. The form's
  `league_wide_help` field is gone from the Management API.
- The test suite runs with no warnings (it printed 2,067): `datetime.utcnow()`
  is replaced by `backend.core.clock.utcnow()`, which gives the same naive UTC,
  and Pydantic models use `ConfigDict`.

## [0.8.0] - 2026-10-17

### Added
- **Reset a game from the console.** A league's Game reset page lists every
  setting of the game's own reset editor (BRE and FE), in its order, with the
  game's help, default and limits and our notes where they disagree. An admin
  saves a draft, then PERFORM RESET types it into `<EXE> RESET` through
  sr-harness rather than writing `GAME.DAT`, which is checksummed. The hub
  takes the processing lock, backs up the game folder (the last 5 are kept),
  reads both editor pages back against the draft before saving, and on any
  failure restores the folder byte for byte. A PLANETARY run then sends the
  Game Start. Advised minimums warn rather than refuse; a typed league code
  confirms. Rehearsed on a copy of production's 015B and 015F.
- **Reset history**, on the reset page and the league page (admins only).
  Every Game Start the hub passes is recorded: it confirms the console reset
  before it field by field, or lists what disagrees, or is kept as a reset
  seen in packets. `backfill_reset_history.py` reads the packets already on
  disk. A row opens in place into its steps, editor log and what it changed.
- **BRE Configupdate decoded.** Every reset setting but the start date, so
  the form's "current" column shows the league's live settings. It fills in
  at each league's first Configupdate after upgrading.
- **A note on dates and timezones** on the reset form: the hub's zone, and
  that each BBS applies the dates on its own clock.

### Fixed
- **Processing runs named no league.** A run takes every league with work,
  so its `league_id` was never set and the League column always read "-".
  Runs now report `leagues` (e.g. `["015B", "015F"]`) from the packets they
  moved and the files they made; `league_name` is the same list joined.
- **A run's scores looked incomplete.** The Score Files tab listed cards by
  filename alone, so a two-league run showed two `BBSSCORE.ANS` with nothing
  to tell them apart. Files are now grouped by league.
- **Packets counted as waiting after their download.** 1,991 rows from
  11-12 January 2026 have a download time but `is_downloaded` false; a
  download time now counts, and migration `e7b3d1a9c524` sets the flag.
- **Sticky headers and toolbars never stuck**: the main content area was its
  own scroll container though the window is what scrolls.

### Upgrading
- Four migrations (`alembic upgrade head`): `b6d2e8f4a170`, `d4a9c2e7b815`,
  `e7b3d1a9c524`, `a3c8e1f6d092`.
- New runtime dependency: `sr-harness` v0.1.1 (with `pyte`, `wcwidth`),
  installed from gitea. Install `requirements.txt` before restarting.
- Startup now settles any reset a restart interrupted; with none, it does
  nothing.

## [0.7.1] - 2026-10-14

### Changed
- **The lock no longer downgrades production.** 0.7.0's lock was seeded from
  the dev venv, which was behind production on seven packages. They are now
  locked at production's versions: certifi 2026.7.22, cryptography 46.0.5,
  multidict 6.7.1, pyasn1 0.6.2, pycparser 3.0, soupsieve 2.8.3, websockets
  16.0. 0.7.0 was never deployed.

## [0.7.0] - 2026-10-14

### Fixed
- **A board added through self-service never reached the other boards.**
  Approving it regenerated the hub-side nodelist (the one you can download),
  but members only receive a nodelist when the hub's own game sends it, which
  BRE does on a maintenance day after its `BRNODES.DAT` changes. Nothing
  changed that file, so the new board was missing from the hub's game and
  from every member (prod, 015B/015F, Tentacle BBS). Generating a nodelist
  now also writes it into the hub game's nodes file, under the name and case
  the install already uses, and only when the content differs, so an
  unchanged nodelist is not resent. This covers approvals, membership edits
  (at the next processing run) and `POST /leagues/{id}/generate-nodelist`,
  which now returns `warnings` when a league has no usable `game_folder`.
  Proved on the live rig: `tests/live/test_nodelist_publish.py`.

### Added
- **Sample client config on the BBS's page.** The Client Information card
  links a `config.toml` (Linux) and `config.psd1` (Windows) for the BBS, for
  its own sysops and admins (`GET /clients/{id}/config/{linux|windows}`). It
  is the file a claim hands back, with the hub address, client ID and
  current leagues filled in, but the secret is a CHANGE-ME like the game
  paths: the hub keeps only its hash. Downloading changes nothing.

### Changed
- **Dependencies are locked with uv.** `pyproject.toml` lists them as ranges,
  `uv.lock` holds the exact versions (indirect dependencies included), and
  `uv sync` builds `.venv` from it. `requirements.txt` is now exported from
  the lock, so the deploy playbook's `uv pip install -r requirements.txt`
  installs exactly what CI tested; CI fails if it falls out of step. pytest
  and pytest-asyncio moved to the dev group and are no longer installed in
  production. No version changed.
- **FastAPI 0.128.0, Pydantic 2.12.5, pydantic-settings 2.12.0** (were
  0.115.0, 2.10.0, 2.6.0). Deploying needs `uv pip install -r
  requirements.txt` before the restart.
- **API docs are split per API and kept current.** `docs/API.md` and
  `docs/openapi.json` mixed both APIs in one file with one shared schema
  list, and had not been regenerated since 0.5.0. `export_api_docs.py` now
  writes `docs/service-api.{json,md}` and `docs/management-api.{json,md}`,
  each spec exactly what that API serves at its `openapi.json`, keys sorted
  (the service spec is the one `export_openapi.py` gives nova-client).
  `tests/test_api_docs.py` fails while they are stale, so regenerate them in
  the commit that changes an API, a release's version bump included.
- **The live rig drives the games through sr-harness.** The rig's pty runner,
  screen driver, 8.3 guard and BRE player walk were split out as the
  standalone `lime/sr-harness` library (which also plays Falcon's Eye), and
  the rig now installs it, pinned to v0.1.1, from `tests/live/requirements.txt`.
  CI installs it too. Test-only: nothing in the product changed.

## [0.6.0] - 2026-10-12

### Added
- **Sysops apply to join; the admin approves.** A public `/join` page takes a
  signed-in sysop's BBS details (name, sysop alias, location, address, OS) and
  the leagues they want. The admin reviews the queue under Admin >
  Applications, picking each league's BBS number and FTN address (suggested:
  the BBS's number elsewhere, else the lowest free one). Approving creates the
  BBS, makes the applicant its owner, adds the memberships, regenerates the
  leagues' nodelists and issues a claim link bound to the applicant, all in
  one transaction. Rejecting records a note the sysop sees. A sysop can
  withdraw while it waits; one waiting application per account.
- **More leagues from the console.** An owner asks for more leagues on their
  BBS's page; approval adds the memberships, and the credentials don't change.
- **Claim links bound to an account.** Only that account, signed in, can
  claim one, so a forwarded link is useless to anyone else. Approval issues
  them; the admin can also bind a link to one of a BBS's owners. The bound
  sysop collects it from their BBS's page. Unbound links still work for a
  sysop with no account.
- **Verify progress** on each BBS's page: Approved, Credentials claimed,
  First sign-in, First upload, Active (seen in the last two days), so a node
  stuck at a step shows without asking. The hub now records each BBS's first
  sign-in and first upload; the upgrade fills both in for BBSes already
  running.

### Changed
- Attacks & Traffic labels each league with its number and game ("015B
  Medusa Test League 015"), since a BRE and an FE league can share a name,
  and has a Refresh button that keeps the filters.
- The console's sidebar stays the height of the window, so sign-out and the
  version stay on screen on a long page.

### Fixed
- Opening /join or /how-it-works directly while signed out went to the
  sign-in page instead.

### Upgrading
- One migration: the applications table, each BBS's first sign-in and first
  upload (filled in from its history), and claim links bound to an account.
  Claim links already issued stay unbound and keep working.

## [0.5.1] - 2026-10-12

### Added
- **A public "How it works" page** at `/how-it-works`, for a sysop deciding
  whether to join. It maps each FTN piece (mailer, session password, tosser,
  nodelist, maintenance event) to what replaces it, says what stays on their
  machine, which client to run on Windows or Linux, what a good first run
  looks like, and the gotchas that have bitten live nodes. No sign-in needed;
  linked from the sign-in page and from claim links. The client download is
  the page's call to action; the hub's own source sits apart in a "For the
  curious" box.
- `export_openapi.py` writes the Service API's OpenAPI spec as JSON, with the
  hub version in `info.version`. nova-client vendors it as
  `openapi/service-api.json` and checks its mock hub against it in CI.
- Nodelist downloads honour conditional requests (#80).
  `GET /service/api/v1/leagues/{id}/nodelist` answers `304 Not Modified` to a
  matching `If-None-Match`, or to an `If-Modified-Since` no older than the
  file. The hub already sent `ETag` and `Last-Modified` but never answered 304,
  so the PowerShell client re-fetched an unchanged nodelist on every sync. A
  304 leaves `downloaded_at` alone, so it still means the last real transfer.
- An admin can rename a league and edit its description from the league's
  Edit dialog. The name is only shown in the console; the league number and
  game, which the games and nodelists use, don't change. Each edit to a
  league is recorded in the audit log.

### Fixed
- Deleting a BBS that was still in a league failed with a server error. The
  hub now refuses, naming the leagues, and the Delete dialog says so before
  you press it: remove the BBS from its leagues first.
- **"Routes/BBS info command failed: Unknown error" after every run (#83, #85).**
  BRE and FE end `ROUTEINFO` and `BBSINFO` with DOS errorlevel 1 even when they
  succeed. Since 0.3.0 passed the real exit code through (`script -e`), each
  working run logged two false warnings (1,204 pairs on production since
  2026-09-10), while `routes.lst` and `bbsinfo.lst` were written and ingested
  every time. These two commands are now judged by whether their listing file
  was written during the run, and a warning names the stale file when it was not.
- **No more "Unknown error".** A non-zero dosemu exit now reports its exit code
  and transcript path, for every command including `PLANETARY`.
- **Hub logs are plain text in the journal (#84).** loguru was forced to colour
  its output, and journald stores a line containing ANSI escapes as an array of
  byte values, so hub lines reached OpenObserve as `["27","91",...]` and could
  not be searched. Colour is now used only when stdout is a terminal.

### Upgrading
- `backfill_attacks.py` fills the Attacks and Traffic views from the packets
  still on disk, for an upgrade from 0.4.0 or earlier. It only adds rows and
  can be run again safely.

## [0.5.0] - 2026-10-12

### Added
- **Claim links** replace sending a client secret over chat. An admin issues
  one from the BBS's page; the sysop opens it and presses Claim, and the hub
  generates the secret then and shows it once, with a ready-made client config
  (`config.psd1` for Windows, `config.toml` for Linux) listing their leagues
  and BBS numbers. A link works once, expires after 72 hours, and a newer one
  supersedes it; a used link says when and from what IP. Only the token's hash
  is stored. Opening the link changes nothing -- claiming is a button -- so a
  chat app's link preview cannot use it up.
- `[server] public_url`: the address sysops reach the hub at, used in claim
  links and the configs they hand out.
- `GET /service/api/v1/me`: the calling BBS and the active leagues it is in,
  with its BBS index in each. Nova Client's connection test
  (`--test-connection` / `-TestConnection`) compares these with its config,
  and the claim page now tells sysops to run it first.
- **Address book** (`/address-book`): every BBS against every active league,
  with its index and FTN address in each. A BBS whose index differs between
  leagues is flagged.
- Adding a BBS to a league pre-fills its index from its other leagues when
  they agree, and says so when they do not.
- **FTN addresses belong to the BBS.** An address is held by one BBS, unique
  across the hub, and a BBS may hold several; each league membership links to
  one of its own BBS's addresses. Before this an address was free text on each
  membership, and production had `135:135/20` assigned to two BBSes in two
  leagues. Admins assign, renumber and remove addresses on the client page; an
  address still used by a league cannot be removed.
- **Edit a league membership** in place -- its BBS index and address -- rather
  than deleting and re-adding it. `PATCH /leagues/{id}/members/{membership_id}`.
- **Download a league's current nodelist** from the league page, and from each
  membership on the client page (`GET /leagues/{id}/nodelist`).
- `tools/release.sh <tag>` publishes a version's section of this file as the
  release notes on GitHub and gitea.
- MIT licence.
- **Sysop accounts.** Sysops sign in through an identity provider (WorkOS
  AuthKit), configured in a new `[identity]` table; with it unset the hub
  works as before. The first sign-in makes a sysop account that owns nothing
  and sees nothing until an admin adds it as a BBS's sysop (the new Sysops
  card on the client page). The hub admin's password still works, as the way
  in when the provider is down. A sign-in is never attached to an existing
  account by matching email: an admin issues a **sign-in link** from the Users
  page, which works once, for 72 hours, for the account it names. Admins can
  also remove an account's sign-in.
- **What a sysop sees** is limited, on the server, to their own BBSes and the
  leagues those are active in: dashboard, alerts, processing runs (their own
  packets, no transcript), leagues (active members, no install paths), the
  address book and nodelists. Anything else is a 404. A test fails if a
  management route is added without either admin-only or this scope.
- **Audit log** (`/admin/audit`, `GET /audit`): who created, changed or
  deleted a BBS, issued or used a claim or sign-in link, assigned an FTN
  address, added an owner, or changed a user or role, with when and from what
  IP.

### Changed
- Each game's names (letter, code, nodelist and nodes-file names) live in one
  table, `backend/services/games.py`, mirrored in `frontend/src/games.ts`. An
  unknown game letter is now an error instead of being treated as Falcon's Eye.
  Contributed by Andy Alt (GitHub PR #1).

- Movements, attacks and the traffic view are admin-only: they show every
  league's game intelligence.
- An admin cannot remove their own admin role.

### Removed
- `PUT /leagues/{id}/members/{membership_id}/bbs-index` and `.../fidonet`,
  replaced by the `PATCH` above.

### Upgrading
- Migration `a7d3e9f15b20` copies each membership's address onto its BBS. It
  refuses, naming them, if one address is held by more than one BBS; give one of
  them a different address and re-run. Nothing is changed until it succeeds.
- Migrations `6d2f8a41c9e7` and `9a4b2e7c1f05` add provider sign-in to user
  accounts, BBS owners, the audit log and sign-in links. Existing accounts
  keep their passwords.
- To turn on provider sign-in, fill in `[identity]` (see
  `config.toml.example`) and register
  `<public_url>/management/api/v1/auth/sso/callback` as a redirect URI with
  the provider. Then connect the admin account's own sign-in with a link from
  the Users page.
- Reinstall the requirements (`pip install -r requirements.txt`): `httpx` is
  now needed at runtime, for provider sign-in, and `aiohttp` moves to 3.14.3.

## [0.4.0] - 2026-09-17

Shows what the games actually exchanged, and stops guessing about what went
missing.

The question this release answers -- "a player says an attach went missing in
transit, what does the hub know?" -- turned out not to be answerable by counting
sequence numbers. Both games burn a number at every game-day rollover, so across
eight months of production data every busy route shows exactly one lone missing
number per active day (232 days of 239 on one route, 237 of 241 on another, 109
of 111 on a third), each at that route's own maintenance time. A lone gap is the
game working normally and cannot be told apart from a real loss. So the answer is
no longer an alarm; it is the games' own account of what moved, shown to someone
who knows what their league should look like.

### Added
- **Movements.** Every item the games exchange -- its type, and which node sent
  it to which -- is read from each run's `/DETAILED` output and recorded in
  `processing_run_items`. A new `/movements` page leads with the shape of the
  traffic (by type, by node pair, by day) and a filterable table underneath;
  each processing run gains a "What Moved" tab grouped by route. Stored rather
  than parsed on demand because retention drops transcripts after 30 days, and a
  history that silently empties after a month is worse than none.
- `tools/backfill_movements.py` recovers movements from transcripts still held
  on existing runs -- about 1,176 runs on production, the retention window.
  Report-only by default, skips runs already recorded, inserts only.
- `tests/live/serve.py` serves the rig's hub with a real uvicorn and the built
  frontend, so the UI can be looked at with real rig data. `--build` plays an
  actual round first. The scenarios drive the hub in-process, so until now
  nothing listened and the rig's UI could not be seen at all.

### Changed
- **Sequence gap alerting is off by default** (`[processing]
  sequence_alerts_enabled`). Enabled, it fires about three times a day on
  production and every one of them is the daily rollover described above; the
  real loss it exists to catch would arrive as the fourth identical line that
  day. That is how the previous detector reached 705 unresolved false alerts and
  made a genuine loss unfindable. Gaps are still detected and recorded either
  way -- what is switched off is ringing a bell about them. Set it true to
  restore the alerts.
- Sequence alerts, when enabled, are bounded to recent gaps
  (`sequence_alert_max_age_days`, default 14). A missing packet is actionable
  only while it might still be chased. Against production's history: no bound
  599 alerts, 30 days 90, 14 days 42, 7 days 21.

### Fixed
- The transcript parser invented item types. dosemu repaints the emulated
  screen, and a painted line runs two records together with no separator, so a
  loose type pattern ran past the end of the first record and reported types
  like `Recon Request DeCompress: Old: 2 New: 2 %: 0.0% Type: Recon Request`.
  Harmless in a command-line tool, a row in a table someone reads once it is a
  product feature. It also existed in two copies, which is how the bug survived
  in one after being understood in the other; both are now thin wrappers over
  `backend/services/transcript_service.py`.

### Fixed
- Sequence gap detection was blind on every route that had wrapped, which by now
  is every busy route in production. Wrap-around was *inferred* -- sort the
  numbers, find the one gap wider than 500, splice there -- which can represent
  exactly one wrap. League 3's route 02->01 has sent 5,891 packets over eight
  cycles, and sorted into a set those collapse into a flawless 000-999 run with
  no gap to find, so the detector reported nothing missing there no matter what
  went astray. Cycles are now counted from arrival order instead, and the gap
  arithmetic runs in a space that only increases, where a wrap is a step of one
  and needs no special case.
- A game reset restarts the numbering early, and used to look like either a wrap
  or a loss of everything between where the game stopped and 999. Resets are now
  told apart from wraps by where the old cycle ended, and the distance across one
  is not counted as missing packets. Production's busiest route has two, at 494
  and 633.

- Gap detection reported a confident "no gaps" on the hub's own outbound routes,
  which it cannot know. Packets the hub generates are recorded by
  `collect_outbound_packets`, which updates the existing row when a filename is
  reissued rather than adding one -- right for delivery, since it resets
  `is_downloaded` so the client re-fetches, but it means a wrapped route's rows
  are a fixed table of 1,000 slots instead of a history. Those routes are now
  skipped rather than given a false all-clear.

### Added
- `tests/live/rig/grind.sh` walks a rig install through the whole sequence space,
  and `tests/live/rig/dupseq.sh` checks whether a receiving game accepts a
  reissued filename. Both run unattended.
- `sequence_alerts.sequence_epoch` records which time round the numbering a gap
  was, so an alert is identified per cycle. Without it "missing 992" names one
  packet per cycle and a stale alert could swallow a real loss.
- `tools/sequence_timeline.py` reports a route's wraps and resets from exported
  data, without running the hub.

## [0.3.2] - 2026-09-15

### Fixed
- Retention honoured `retention_days` in the database and ignored it on disk.
  Every dosemu transcript is written to `<data_dir>/logs/dosemu/*.log` before it
  is copied into `ProcessingRun.dosemu_log`, so blanking the column left the
  file: production held 53,930 log files and 860 MB across eight months while
  the database tier was working correctly. The daily pass now deletes aged log
  files too, bounded to that one directory and to `.log` files in it, without
  recursing or following symlinks.

### Added
- `deploy.sh` prunes its own database backups, keeping the three most recent.
  Each deploy leaves a ~70 MB copy, and nothing had a ceiling.
- `deploy/deploy.sh` and `deploy/prune_backups.sh` are in the repository. The
  script that deploys production had existed only on production.

## [0.3.1] - 2026-09-14

### Fixed
- The login page carried `Nova Hub v0.2.0` as a literal, which is where the
  version was read from and which had been wrong since 0.2.0. It is now baked in
  from `package.json` at build time -- the page cannot ask the API, being the
  page you see when you are not authenticated -- and a test fails if a version
  is hardcoded in a `.vue` file again, or if the frontend and backend versions
  drift apart.

## [0.3.0] - 2026-09-14

First tagged release since 0.1.0, and the version production is pinned to.
Thirty-five commits; the ones that change behaviour:

### Security
- Service tokens carry a `type` claim, so a management session token can no
  longer be presented to the service API or the reverse. Every token issued
  before the upgrade is rejected; clients re-authenticate on their next sync.
- Rate limiting counts failed authentication attempts only, so a healthy client
  cannot trip it.
- `min_password_length` and `cookie_secure` are stated rather than inherited.

### Added
- Two-tier retention. `retention_days` was configured, documented and never
  read for the life of the project; it now blanks aged transcripts and generated
  file bodies while keeping every row, count and filename. `VACUUM` stays an
  opt-in operator step.
- Out-of-band alerting via email or webhook, disabled until a transport is
  configured.
- `packets_unconsumed` on a processing run: packets copied into a game's inbound
  folder that the game never ingested are counted and left in place to be
  retried, instead of being deleted along with the evidence.
- A live test rig on real dosemu with real games, covering BRE and Falcon's Eye.
- `GET /management/api/v1/system/version` reports version, commit, commit date
  and whether the deployed tree is dirty. The admin sidebar shows it.
- City, state and country on clients, and the hub's per-league FidoNet address
  and routing mode on leagues, all editable in the UI.

### Fixed
- Generated nodelists contained no node 1 and no `HOST` routing line, because
  the hub has no client record to iterate. They are now written from config plus
  the league's own address, with CRLF endings, atomically, and generation
  refuses rather than overwriting a good file with a partial one.
- Dosemu failures were reported as successes: `script` masked the child's exit
  code, so a run that never started was recorded as completed.
- Sequence gap detection no longer raises false alerts on sparse routes or at
  wraparound.
- Multi-league processing attributed generated files to the wrong league.
- League deletion failed on foreign key constraints.

### Removed
- The WebSocket endpoints, which nothing in either the hub or the client used.


## [0.1.1] - 2026-07-24

### Fixed
- dosemu failing to start when the hub has no controlling terminal.

## [0.1.0] - 2026-01-08

### Added
- Initial MVP release
- Complete database schema with Alembic migrations
- OAuth2 authentication for BBS clients
- Web dashboard with real-time statistics
- Packet upload/download API
- WebSocket support for live updates
- Sequence validation and alerting
- Admin user management
- BBS client management
- Comprehensive documentation

### Fixed (2026-01-08)
- Fixed missing `alembic/env.py` configuration file
- Fixed missing `alembic/script.py.mako` template
- Fixed database path configuration to separate code and data directories
- Added missing `routers/auth.py` OAuth authentication module
- Added missing `app/services/packet_service.py` service
- Fixed database field name mismatches in `routers/web.py`:
  - `is_admin` → `is_superuser`
  - `password_hash` → `hashed_password`
  - `league.league_number` → `league.league_id`
  - `Packet.received_at` → `Packet.uploaded_at`
  - `packet.retrieved_at` → `packet.downloaded_at`
  - `Packet.generated_by_run` → `Packet.processing_run_id`
  - `run.error_message` → `run.stderr_log`
  - `run.dosemu_output` → `run.dosemu_log`
  - `client_secret_hash` → `client_secret`
- Fixed `main.py` database initialization to use config.toml
- Added missing `Session` import in `routers/web.py`
- Created `create_admin_sql.py` script to work around passlib/bcrypt compatibility issues
- Pinned bcrypt version to 4.0.1 in requirements.txt

### Documentation
- Updated `docs/SETUP_GUIDE.md` with complete installation instructions
- Created `docs/QUICKSTART.md` for rapid deployment
- Updated `README.md` with corrected quick start steps
- Added troubleshooting sections for common issues
- Added systemd service example for production deployment

## Known issues

### A genuine Falcon's Eye packet loss does not raise an alert
The sequence validator's density and stride gates stop `015F`'s naturally sparse
numbering from raising false alerts, but the cost is symmetrical: a real lost
Falcon's Eye packet no longer raises one either. Separating a true loss from
ordinary sparse numbering needs the game's own `ROUTEINFO` output, not arithmetic
over filenames.

### Wrap-around is inferred from the data, not tracked
Sequence numbers run 000-999. The validator finds the wrap by looking for a step
larger than 500 inside the window it was handed. That holds for a single wrap in
dense traffic, but it cannot tell a wrap from a genuinely large gap, and it has
nothing to say about a window spanning more than one wrap. Carrying an epoch
alongside the number would remove the guess.

### `passlib` is an unused dependency
`requirements.txt` pins `passlib[bcrypt]==1.7.4` and `bcrypt==4.0.1` against a
compatibility problem that no longer applies: nothing imports passlib. Both the
application (`backend/core/security.py`, `backend/models/database.py`) and
`create_admin_sql.py` call bcrypt directly.

## Upgrading

Production is pinned to a tag and deploys from gitea. On `novahub-vtr`:

```bash
sudo -niu novahub /home/novahub/deploy.sh          # what is running, tags available
sudo -niu novahub /home/novahub/deploy.sh v0.3.1   # pin to a version
sudo systemctl restart nova-hub                    # deliberately separate
```

`deploy.sh` backs up the database, checks the tag out on a detached HEAD,
rebuilds the frontend, applies migrations and validates the config. It refuses to
run if the working tree is dirty, since checking out over hand-edited production
files would destroy them silently.

Two things it deliberately does not do. It does not restart the service -- that
stays a human decision. And it does not touch `config.toml` or `frontend/dist`,
both of which are gitignored; `dist` is rebuilt rather than delivered, which is
why a bare `git checkout` would otherwise leave the UI on the previous version.

After a restart, hard-reload the browser: `index.html` is not content-hashed, so
a cached copy keeps asking for the old bundle.

## Contributing

When making changes:
1. Update relevant documentation
2. Add entry to this changelog
3. Create database migration if schema changes
4. Update requirements.txt if dependencies change
5. Test upgrade path from previous version
