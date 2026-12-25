### Fixed
- **A live-rig run can be cancelled** (#310). Cancelling the workflow used to
  leave pytest and the games playing on under sudo, holding the rig lock, and
  the job stuck as running. The rig lock now stops the whole run when the shell
  that started it is killed, its sudo is killed, or a TERM, INT or HUP reaches
  it, and frees the lock.
