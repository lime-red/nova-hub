### Changed
- **The hub refuses to start on a database that is behind its code** (#247).
  The log line says to run `alembic upgrade head`. Before, code pulled
  without its migration started normally and then returned 500s on whichever
  pages touched the new tables. A database that is *ahead* of the code, as
  after rolling back to an older tag, is logged as an error but the hub still
  starts. `deploy.sh` already migrates before the restart, so a normal deploy
  is unaffected.
