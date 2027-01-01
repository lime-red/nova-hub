### Added

- Member Status: an admin can dismiss a packet the hub's game ignored as a
  duplicate (BRE, FE) or refused (IB), one at a time or all of a board's at
  once. A dismissed packet stops counting towards the board's state; the row
  keeps the mark and who dismissed it, and the audit log records it (#417).
- The IB hub panel: an admin can discard a packet the hub's game is holding.
  It moves to `packets/discarded/<league>/`, is kept for
  `[processing] packet_retention_days`, and is audit-logged. Refused while a
  processing run or league order is using the game (#417).

### Changed

- Migration `b5e2d8c41f73` adds two nullable columns to `packets`
  (`game_ignore_dismissed_at`, `game_ignore_dismissed_by`).
