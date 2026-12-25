### Added
- **`deploy/check-logs.sh`, the post-deploy log check** (#283). It counts the
  hub's error lines since a time and shows the last of them, on the host or
  from a journal piped over ssh. An inline `journalctl … | grep ERROR…` typed
  over ssh put the pattern into tailscaled's log of the command line, so every
  production deploy set off a false "novahub-vtr error" alert. `deploy.sh` and
  the README now name the script as the check.
