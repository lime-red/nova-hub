#!/bin/sh
# The post-deploy log check (#283). Counts nova-hub's error lines since a time
# and shows the last of them.
#
#   deploy/check-logs.sh --since 02:29:45            on the host, reads the journal
#   ssh novahub-vtr journalctl -u nova-hub --since 02:29:45 --no-pager \
#     | deploy/check-logs.sh -                       on your machine, reads stdin
#
# Run it this way, never as an inline `journalctl ... | grep ERROR...` over ssh:
# tailscaled logs every ssh session's full command line to the host's journal,
# so a pattern typed there is itself an "error" line, and every deploy set off
# the novahub_vtr_error_logs alert it was checking for. The pattern lives here
# alone, and neither form above puts it on a command line.
#
# Options: --since TIME (journalctl's syntax; default: 10 minutes ago),
# --unit UNIT (default nova-hub), --lines N (how many to show; default 20).
#
# Exit 0: no error lines. 1: some, shown. 2: bad arguments, or the journal
# could not be read (so "no errors" is never claimed from a read that failed).
set -u

SINCE="10 min ago"
UNIT=nova-hub
LINES=20
FROM_STDIN=0
# The words an error line holds: loguru's "| ERROR |" and "| CRITICAL |",
# uvicorn's "ERROR:", and a Python traceback.
PATTERN='ERROR|Traceback|CRITICAL'

usage() {
  echo "usage: check-logs.sh [--since TIME] [--unit UNIT] [--lines N] [-]" >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --since) [ $# -ge 2 ] || usage; SINCE=$2; shift ;;
    --unit) [ $# -ge 2 ] || usage; UNIT=$2; shift ;;
    --lines)
      [ $# -ge 2 ] || usage
      case "$2" in ''|*[!0-9]*) usage ;; esac
      LINES=$2; shift ;;
    -) FROM_STDIN=1 ;;
    *) usage ;;
  esac
  shift
done

log=$(mktemp) || exit 2
trap 'rm -f "$log"' EXIT
if [ "$FROM_STDIN" = 1 ]; then
  cat > "$log" || { echo "could not read the log from stdin" >&2; exit 2; }
  where="stdin"
else
  if ! journalctl -u "$UNIT" --since "$SINCE" --no-pager > "$log" 2> "$log.err"; then
    cat "$log.err" >&2; rm -f "$log.err"
    echo "could not read the journal of $UNIT (is this user in systemd-journal?)" >&2
    exit 2
  fi
  rm -f "$log.err"
  where="$UNIT since $SINCE"
fi

count=$(grep -cE "$PATTERN" "$log")
if [ "$count" -eq 0 ]; then
  echo "no error lines in $where ($(wc -l < "$log") lines read)"
  exit 0
fi
echo "$count error line(s) in $where; the last $LINES:"
grep -E "$PATTERN" "$log" | tail -n "$LINES"
exit 1
