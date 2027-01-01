### Fixed
- **`deploy.sh`'s integrity check opens the database it backed up, whatever
  its name** (#414). A `#` or `?` in the path ended the SQLite URI early, so
  the check could open another file and report it `ok`.
- **`deploy.sh`'s success banner gives a rollback that works after a
  migration** (#415). It said to deploy the previous tag first, which can't
  read the new schema. It now says to stop the hub, keep the database and its
  WAL, check and restore the pre-migration backup, then deploy the previous
  tag.
