### Fixed
- **A board index that changes hands no longer hands over the last
  holder's queued packets** (#409). Each delivery row now records the client
  that held its board when the row was made, and a board lists and downloads
  only its own rows. Migration `f1c7a3d94e28` gives each packet still waiting
  the client that holds its board now, unless that member joined after the
  packet was queued. A nodelist row goes to the board's current holder.
- **A BRE/FE upload arriving while the hub's game runs is no longer
  archived unprocessed** (#406). A batch moves the uploads it hands the game
  into `packets/claimed/<run>/` first and archives them from there, so a
  same-name upload meanwhile waits in inbound for the next batch. A failed
  run puts its uploads back. Uploads are written to inbound whole, through a
  temporary file.
