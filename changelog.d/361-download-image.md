### Added
- **Download a golden image from the Game Images page** (#361). It's admin
  only, like the rest of the page, because a BRE or FE image carries the
  game's registration keys. The hub checks the image against its manifest
  first, sends the same `.tar.gz` that make_golden.py writes and Upload takes
  in, and records each download in the audit log.
