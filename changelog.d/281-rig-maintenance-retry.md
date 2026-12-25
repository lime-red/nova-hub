### Fixed
- **The multi-day rig scenarios retry a game day whose run never reached
  maintenance** (#281). Now and then a dated BRE run prints its start-up and
  nothing more. `rig.node.maintain()` runs it once more, as `force_packet`
  already did for REQUEST and OUTBOUND, and fails with both transcripts' tails
  if it still did nothing.
