### Added
- **The hub says when its own BRE or FE threw a packet away as a duplicate**
  (#402). Both games skip a file whose 12-byte header they have already seen,
  and two boards that write a packet in the same second write the same header.
  After each run the hub matches the game's transcript against the files it was
  given and marks the one it ignored, and the file read in its place.
  - Member Status: a new state, "Hub game ignored a packet from it", names the
    packet and what it was taken for, with an expandable list of the records
    it held. It shows for 7 days.
  - Attacks and traffic: anything that reached the hub only in that packet
    shows as ignored by the hub game, not as delivered or awaiting pickup.
  - The migration adds three nullable columns to `packets`.
