### Fixed
- **A failed config validation stops a deploy** (#382). `deploy.sh` piped
  `run.py --validate` into `tail`, whose exit status hid the failure, so a dev
  deploy restarted and a pinned one said "Deployed".
- **A pinned deploy that stopped partway can be run again** (#381). The
  checkout comes before the venv, frontend, migrations and validation, so a
  rerun used to see HEAD at the target and say "Nothing to do". The script now
  records the commit only once every step has passed
  (`~/deploy-deployed-commit.txt`), and a rerun at a checked-out but unfinished
  target does every step again, keeping the rollback commit it had.
