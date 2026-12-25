### Added
- **A live-rig dispatch takes `select` and `client`** (#282). `select` (a
  pytest `-k` expression) reruns one scenario; `client` picks the nova-client
  branch, tag or commit. `nightly.sh` refuses either outside a narrow pattern.
  Dispatching the workflow on a branch is now the documented way to rig-test a
  PR, instead of ssh.
- **A failed rig run keeps its transcripts** (#282), in
  `/srv/novatest/logs/runs/<run number>/<part>/` for 30 days, so the next run
  no longer overwrites them before anyone reads them.
