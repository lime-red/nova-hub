### Fixed
- **The dashboard, a league's member status and turnaround, a client's league
  status, and the processing runs list no longer hold up every other request**
  (#369). They were `async def` handlers doing blocking database work on the
  event loop, so boards' polls waited behind them. They now run in the thread
  pool, at most four at a time so polls always find a database connection.
  Each reads from one snapshot, begun before the user's access is read, so the
  rows and what the user may see agree. The Clients list (#365) takes the same
  path. The pages that show these reads (the dashboard, the Clients list, the
  runs, member and league status, turnaround) keep only their newest answer.
