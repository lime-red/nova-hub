### Fixed
- **A hub whose `[hub] bbs_index` isn't 1 is the same board everywhere** (#378,
  #379). League Status and member watching read it as hex, so a hub on 10 took
  board 16 for itself and stopped watching that member; packet routing, the
  sequence check and the attack and traffic traces compared the raw setting
  against hex packet names. All now read it as the nodelist generator does
  (decimal), and compare packets on its hex form. The league page's routing
  preview shows the hub's real node number instead of always 1.
- **One recon dated day 00 of January in year 1 no longer loses a board's whole
  BBSINFO listing** (#385).
