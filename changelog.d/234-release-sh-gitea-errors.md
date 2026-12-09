### Fixed
- **`tools/release.sh` says why gitea refused a release** (#234). A token
  without `write:repository`, or a bad one, used to end the script silently,
  after the GitHub release, with no gitea release made. It now prints gitea's
  message and the scope the token needs, and exits 1.
