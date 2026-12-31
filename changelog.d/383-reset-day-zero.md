### Fixed
- **A BRE or FE reset that starts the game on 31 Dec no longer fails its
  read-back** (#383). The editor shows that day as "01/00/<next year>", and the
  hub now reads day 00 as the day before the 1st, as it does for recon since
  #364. A Game Start dated that way also decodes its start and join dates
  instead of dropping them.
