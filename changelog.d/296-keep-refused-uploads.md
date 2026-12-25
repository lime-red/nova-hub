### Added
- **The hub keeps a copy of an Immortal Barons upload it refuses with 409**
  (#296), so a name collision can be diffed against the hub's own copy. Each
  is kept under `packets/refused/<league>/<board>/` beside a record (name,
  boards, client, address, both sizes and sha256s, the row it collided with).
  The same bytes again only bump the record's count and last-seen time. At
  most 50 different bodies are kept per league and board; they go with
  `packet_retention_days`, and with retention off nothing is kept. The client
  still gets its 409, whatever happens to the copy.
