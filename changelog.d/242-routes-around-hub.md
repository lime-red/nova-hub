### Added
- **League Status flags a board that sends mail around the hub** (#242). In a
  league the hub routes (`1 HOST ...`), a board whose route to another member
  skips the hub now shows "Sends mail around the hub". The flag comes from the
  hub game's ROUTEINFO (`3->6` where every other board says `2->1->6`) or from
  packets the board sent straight to another member in the last 7 days. The
  detail names the route and the newest such packet. member_watch logs it as
  `Member status: ... is routes_around_hub`, which the existing log alert
  matches. A board's own `route.cfg` or nodes file causes this; the hub still
  delivers the mail. Prod's 015F board 3 has done it since 2026-10-31.
