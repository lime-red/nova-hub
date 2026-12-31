### Changed
- **Under systemd the hub's log lines carry their syslog priority** (#323).
  Errors are priority err in the journal, warnings warning, and each line of a
  traceback too, so `journalctl -u nova-hub -p err` lists them with no text
  matching. uvicorn's own lines get the same treatment. `deploy/check-logs.sh`
  counts an entry at err or worse as well as the words it matched before,
  reading each entry's priority and message together (`-o json`, so it needs
  python3 on the host).
  Outside the journal (a terminal, a file, the tests) nothing changes.
