### Fixed
- **The BRE emission-schedule rig tests require every game day to reach
  maintenance** (#321). A dud run on a day meant to be silent wrote no packet
  and passed for a silent day. Those runs now go through `rig.node.maintain()`,
  which retries once and otherwise fails. FE's runs are unchanged: the
  maintenance markers were read from BRE transcripts only.
