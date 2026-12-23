### Changed
- **The nightly live rig runs as three jobs: IB release, BRE and Falcon's Eye,
  and IB trunk** (#306). Each passes or fails on its own, so IB trunk failing no
  longer marks the IB release failed. The release job runs first and ends with
  the build it played, as `IB release immortal-barons 0.3.1 (e5abb98)`.
  `tests/live/run.sh --part ib-release|ib-trunk|games` plays one part by hand;
  without it, a run plays all three as before.
- **The nightly live rig's log shows each scenario as it finishes** (#306).
  `nightly.sh` runs pytest with `-v` and lists the 15 slowest scenarios at the
  end. Before, with `-q`, the Actions log showed nothing for half an hour, until
  a full row of dots was done.
