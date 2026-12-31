### Fixed
- **The Clients list no longer takes 30 seconds** (#363). On prod it
  took about 30 s, and because the request ran on the event loop, every other
  request (the clients' polls included) waited behind it. It now runs in the
  thread pool and reads the BBSINFO and ROUTEINFO listings and the hub's IB
  games once rather than once per client. Its counts and last-packet times now
  come from indexes alone.

### Changed
- **Migration `e9c4b7a2d815`** adds three indexes:
  `ix_processing_run_files_league_type`, `ix_packets_league_source_uploaded`
  and `ix_packets_league_dest_uploaded`. Each is created only if it's missing,
  followed by a bounded `ANALYZE`.
