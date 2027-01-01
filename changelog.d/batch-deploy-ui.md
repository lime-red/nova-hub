### Fixed
- **Leaving the dashboard before it had loaded no longer leaves it polling**
  (#398). The 30-second refresh started after the first load answered, so a
  page left while that load was slow kept polling `/dashboard` for the rest
  of the session.
- **A nodelist the hub sends a member shows as a download in the activity
  feed** (#394), not as the member uploading it.
- **`deploy.sh` stops if the database integrity check fails or can't run**
  (#396). It printed the result and carried on.
- **`deploy.sh` refuses to run with `NOVA_HUB_DB_URL` set** (#392). alembic
  migrates that database, while the deploy backs up and checks the one
  `config.toml` names.

### Removed
- **The "Copy as TSV" buttons** on League Status and the Immortal Barons hub
  panel (#401).
