### Changed
- **Turnaround chart: samples over 3 days, not 14, are left off the chart**
  and counted in the table's column, now headed `>3 days` instead of
  "Over 14.0 days". Turnaround is normally minutes to a day, so anything
  longer is a board that was off. A game-cycle gap that began before the
  chosen window is now found too, so it's counted rather than missed.
