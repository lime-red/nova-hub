### Added
- **Turnaround chart on BRE and FE league pages** (#185). One line per board:
  the daily median, in minutes, over the last 7/30/90/180 days. Pick a board
  to see its daily min–max band. A table gives each board's median and sample
  count. There are three measures:
  - **Op and attack turnaround**: send at the hub to result at the hub,
    credited to the target board.
  - **Game cycle**: the gap between a board's Recon Updates reaching the hub's
    game.
  - **Pickup delay**: how long a packet waits at the hub before its board takes
    it.

  Samples over 14 days (a board that was off) are counted, not plotted. API:
  `GET /management/api/v1/leagues/{id}/turnaround?measure=journey|cycle|pickup&days=N`.
