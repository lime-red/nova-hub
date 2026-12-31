### Fixed
- **A deploy can rebuild a venv that has lost its interpreter** (#390).
  `deploy.sh` read `config.toml` and backed up the database with
  `.venv/bin/python`, so after a rebuild cut short every retry stopped before uv
  could rebuild the venv. Until the sync it now uses the venv's Python if it
  runs, else the one uv finds for the pin, else the host's `python3`, and stops
  with nothing changed if none has `tomllib` and `sqlite3`.
