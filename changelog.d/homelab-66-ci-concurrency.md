### Changed
- **CI cancels a PR's superseded test run** (common/homelab#66). A new push to
  a PR cancels that PR's `tests` run still queued or running, so a burst of
  rebases costs the one shared runner one run. Runs on `main`, releases and the
  live rig are never cancelled.
