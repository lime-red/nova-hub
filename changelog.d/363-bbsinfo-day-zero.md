### Fixed
- **On 31 December, League Status no longer says no board has sent a recon**
  (#363). BRE and FE write that day's date in BBSINFO as `01/00/<next year>`.
  The hub couldn't read day 00, so it showed every BRE and FE board as "Hub
  game has not heard from it". Day 00 of a month now reads as the day before
  its first.
