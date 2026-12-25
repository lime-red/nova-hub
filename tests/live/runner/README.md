# The live rig's Actions runner

The live rig only runs on novatest-hl, where the game installs live under their
own unix users. So `.gitea/workflows/live-rig.yml` runs on a runner on that
host, not on the shared docker runner (gitea-runner-hl):

- **gitea-runner (formerly act_runner) in host mode**, as the system user `gitea-runner`
  (home `/var/lib/gitea-runner`), from the `act-runner` systemd unit.
- **Registered to lime/nova-hub alone**, with the one label `novatest`. No other
  repo's workflows can land on it, and no job of this repo lands on it unless it
  asks for `runs-on: novatest`.
- **Capacity 1.** run.sh also takes `/run/lock/novatest-rig.lock`, so a nightly
  run and a run someone started over ssh wait for each other, not collide.
- **One privilege:** `/etc/sudoers.d/gitea-runner` lets it run
  `tests/live/nightly.sh` as `novahub-t`, and nothing else. nightly.sh moves the
  rig checkout forward (main only, fast-forward only, never over local changes)
  and runs `run.sh --setup`; a dispatch on another branch goes through `--try`.

## Installing it

From the rig checkout, as root:

    sudo sh /srv/novatest/nova-hub/tests/live/runner/install.sh

Then register once, with a token from the repo's
Settings → Actions → Runners → Create new runner
(`https://gitea-hl.taild204f.ts.net/lime/nova-hub/settings/actions/runners`):

    sudo -u gitea-runner sh -c 'cd /var/lib/gitea-runner && gitea-runner --config /etc/act_runner/config.yaml register --no-interactive \
      --instance https://gitea-hl.taild204f.ts.net --name novatest-hl --labels novatest:host --token <TOKEN>'
    sudo systemctl start act-runner.service

The token is used once and need not be kept; the registration is
`/var/lib/gitea-runner/.runner`. Deleting that file and the runner in gitea's
settings undoes it.

## Running it

- Nightly at 03:00 UTC, on main.
- **To rig-test a PR or a Renovate batch, dispatch the workflow on its branch**
  (Actions → live-rig → Run workflow, or the API's workflow dispatch), not ssh.
  The run is synced to the branch's `uv.lock` (`--setup --try`), its log is in
  Actions, and its result is the commit's status on the PR. Two inputs:
  - `select`: a pytest `-k` expression, to rerun one scenario after an
    intermittent failure. Each part's job runs it; a part holding none of the
    chosen scenarios passes and says so, but if no part holds any, the run
    fails, so a typo can't pass having played nothing.
  - `client`: the nova-client branch, tag or commit (default `main`). One
    that can't be checked out fails the run, rather than testing the client
    already there.

  A run with either input set is targeted: its release job is named
  `IB release (targeted)` and skips "IB release tested", because only a full
  run is the release's deploy gate.

  `nightly.sh` refuses either if it falls outside a narrow pattern (letters,
  digits and `_ . - ( ) [ ]`, plus spaces in `select`; never a leading `-`).
  Dispatched on a branch, the workflow is the branch's but `nightly.sh` is the
  rig checkout's (main's), so a change to `nightly.sh` itself can only be
  tried after it merges.
- Over ssh (`tests/live/run.sh`, see its header) is for poking at the rig by
  hand, not for a PR's check: nothing records the result.
- Results land in gitea's Actions tab and as the commit's status. They also
  reach OpenObserve's `ci_runs` like every other workflow, which feeds
  `ci_main_failed` and the `ci_live_rig_not_running` alert (no completed run in 26 h).
- The dosemu transcripts of a failed run are copied to
  `/srv/novatest/logs/runs/<run number>/<part>/attempt.*/`, where the next run
  (or a rerun, which keeps the run number) can't overwrite them, and removed
  after 30 days. The scenarios' own hubs' transcripts, from pytest's temporary
  folder, are under `pytest/` there. The job's failure step lists them.
- **Cancelling a run** (Actions → the run → Cancel) stops it as a whole: the
  runner kills the step's shell, and the rig lock (`tests/live/rig_lock.sh`)
  notices that the shell that started sudo has gone, then stops the run's own
  session and everything descended from it, TERM first and KILL 10 s later.
  The lock is free once it has. A TERM that reaches the run through sudo does
  the same (#310). Over ssh, a dropped connection stops a hand-started run too.
