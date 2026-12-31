### Fixed
- **Two more readers take a hub on an index other than 1 for the right board**
  (#388, #389). The attack journeys trusted coordinator-only records from
  member 16 instead of from a hub on 10, and the dashboard's activity feed
  showed that hub's packets as uploads. Both now compare packet names with the
  index in hex, as #378 did for the rest.
