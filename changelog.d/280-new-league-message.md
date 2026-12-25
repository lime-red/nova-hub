### Fixed
- **The new-league rig scenario tells which side lost node 02's IP message**
  (#280). It reads the records of node 02's packet as sent and of the hub's
  packet for node 03, and names both when node 03 misses an item. If node 02's
  packet holds no message, the scenario has the game pack what it still holds
  (OUTBOUND) and sends that too, failing as a game-side loss if there is none.
