### Fixed
- **Cancelling a live-rig run no longer starts its later parts** (#310). The
  games and IB-trunk jobs ran under `if: always()`, which runs after a Cancel
  too. So cancelling stopped the part under way, then started the next one. They
  now run under `!cancelled()`: after a pass or a failure, but not after a
  Cancel.
