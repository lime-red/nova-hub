### Added
- **A league can be marked as a test league** (#291). An admin ticks "Test
  league" in the league's Edit dialog; every league starts public, and the
  migration leaves existing ones public. On the join form, and on a BBS's
  "Ask to join more leagues", a test league carries a "Test" label and the line
  "For testing. It may be reset without notice.", and comes after the public
  leagues. It can still be chosen. The admin reviewing an application sees the
  label on each test league it asks for. Run `alembic upgrade head`
  (revision `b5d2e8f41c93`) before starting this release.
