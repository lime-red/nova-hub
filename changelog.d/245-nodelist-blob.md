### Fixed
- **Nodelist rows no longer hold an older nodelist** (#245). When a nodelist
  was republished, the board's existing row kept the blob it held from before
  nodelists were served from disk. On prod that was an old `1 HOST 2 3 4`
  under the current file's size and checksum. Boards always downloaded the
  right file, but anything reading the row saw the wrong one. Republishing
  now clears the blob, and migration `c7d1e5f83a20` clears the ones already
  there. A new league's setup no longer takes a nodelist for a canary packet.
