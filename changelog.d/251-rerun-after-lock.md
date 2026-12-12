### Fixed
- **Packets uploaded during a game reset or a new league's setup are
  processed as soon as it finishes** (#251). Before, the processing pass they
  asked for was dropped while the reset held the lock, so they waited for
  the next upload.
