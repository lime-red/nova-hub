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
