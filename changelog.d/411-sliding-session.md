### Fixed
- **The console no longer signs you out mid-task a day after you signed in**
  (#411). A session was one token lasting `jwt_expiry_hours` (24) from the
  sign-in, and nothing renewed it, so a console left open logged out exactly
  a day later. Now each use renews it (at most every 15 minutes), so it ends
  after `jwt_expiry_hours` without use, and in any case `session_max_days`
  (new, default 14) after the sign-in. Sessions issued before the upgrade
  keep working and are renewed the same way.
