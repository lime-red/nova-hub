### Added
- **The hub says when its own Immortal Barons refused a packet from a board**
  (#407). Member Status shows "Hub game refused a packet from it" with IB's own
  reason, and an expandable list of what the packet held (its sections and how
  many entries each had, never a message's text), as it does for a BRE or FE
  duplicate (#402). The refused packet is also marked on Traffic and Attacks.
  The usual cause is a board renamed in the hub but not in its own config. A
  new nullable column, `packets.game_ignored_reason`, holds the reason: run
  `alembic upgrade head`.
