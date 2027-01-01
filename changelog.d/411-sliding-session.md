### Fixed
- **The console no longer signs you out mid-task a day after you signed in**
  (#411). A session was one token lasting `jwt_expiry_hours` (24) from the
  sign-in, and nothing renewed it, so a console left open logged out exactly
  a day later. Now each use renews it (at most every 15 minutes), so it ends
  after `jwt_expiry_hours` without use, and in any case `session_max_days`
  (new, default 14) after the sign-in. Sessions issued before the upgrade
  keep working and are renewed the same way.

### Changed
- **Logging out, or an admin changing an account, ends its sessions at once**
  (#411). Logging out records the session as ended, so a renewal another tab
  was already being sent can't bring it back. A new password, a rename, a
  disable, or a provider sign-in removed or replaced ends every session of
  that account (changing your own password keeps the session you did it in).
  Before, those sessions ran on until they expired. Migration `e8b3f6a1d205`
  adds `sysop_users.session_generation` and the `revoked_sessions` table.
