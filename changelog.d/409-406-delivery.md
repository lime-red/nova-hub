### Fixed
- **A board index that changes hands no longer hands over the last
  holder's queued packets** (#409). Each delivery row now records the client
  that held its board when the row was made, and a board lists and downloads
  only its own rows. A download serves only the bytes its row is. A nodelist
  row goes to the board's current holder.
- **Deliveries no board can rightly collect are quarantined** (#409): what
  waited for a member when it gave up its index, and a pending BRE/FE packet
  rewritten after its board changed hands. They leave every queue and
  listing, Member Status no longer counts them, and IB retention lets them
  go. Migration `f1c7a3d94e28` gives a packet still waiting its board's
  holder only where that holder's own uploads show it had the board when the
  packet was queued, and quarantines the rest that have a holder.
- **A BRE/FE upload arriving while the hub's game runs is no longer
  archived unprocessed** (#406). A batch claims only the uploads whose bytes
  are its own rows' into `packets/claimed/<run>/` and archives them from
  there. A later upload under the same name waits for the next batch, and
  the row it replaced is marked, not routed. A failed run puts its uploads
  back without overwriting a newer one, and claims left by a hub that
  stopped mid-run are put back at startup. Uploads are written to inbound
  whole, through a temporary file that a failure removes.
