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
