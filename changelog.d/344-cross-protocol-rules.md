### Fixed
- **League Status no longer warns about boards whose only difference is a
  newer game protocol** (#344). An IB rules fingerprint is computed per
  protocol, so right after a game update a board and the hub can differ with
  the same settings. When the two sides state different protocols, the board
  now shows "Updated; waiting for the hub's next packet" instead of a
  warning. A real mismatch is now labelled "Ruleset differs from the
  league's", and its detail gives both fingerprints and says this is normal
  for a short time after an update or a rules change. Rows gain `protocol`
  and `hub_protocol`.
