#!/bin/sh
# The post-deploy log check (#283). Counts nova-hub's error lines since a time
# and shows the last of them.
#
#   deploy/check-logs.sh --since 02:29:45                         on the host
#   ssh novahub-vtr sh -s -- --since 02:29:45 < deploy/check-logs.sh  from your checkout
#
# The second form sends this script's text over ssh and runs it on the host, so
# the journal is read and checked there, and ssh's exit status (255 if the
# connection drops) comes back as the check's. Never run an inline
# `journalctl ... | grep ERROR...` over ssh: tailscaled logs every ssh
# session's full command line to the host's journal, so a pattern typed there
# is itself an "error" line, and every deploy set off the novahub_vtr_error_logs
# alert it was checking for. The pattern lives in this file alone, and neither
# form above puts it on a command line.
#
# Options: --since TIME (journalctl's syntax; default: 10 minutes ago),
# --unit UNIT (default nova-hub), --user (a user unit, as deploy.sh --here
# restarts), --lines N (how many to show; default 20).
#
# Exit 0: no error lines. 1: some, shown. 2: bad arguments, or the journal could
# not be read in full (journalctl failed or warned, e.g. that this user may not
# see system messages), so "no errors" is never claimed from a doubtful read.
set -u

SINCE="10 min ago"
UNIT=nova-hub
LINES=20
SCOPE=
# The words an error line holds: loguru's "| ERROR |" and "| CRITICAL |",
# uvicorn's "ERROR:", and a Python traceback.
PATTERN='ERROR|Traceback|CRITICAL'

usage() {
  echo "usage: check-logs.sh [--since TIME] [--unit UNIT] [--user] [--lines N]" >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --since) [ $# -ge 2 ] || usage; SINCE=$2; shift ;;
    --unit) [ $# -ge 2 ] || usage; UNIT=$2; shift ;;
    --user) SCOPE=--user ;;
    --lines)
      [ $# -ge 2 ] || usage
      case "$2" in ''|*[!0-9]*) usage ;; esac
      LINES=$2; shift ;;
    *) usage ;;
  esac
  shift
done

log=$(mktemp) || exit 2
err=$(mktemp) || { rm -f "$log"; exit 2; }
trap 'rm -f "$log" "$err"' EXIT
where="$UNIT${SCOPE:+ (user unit)} since $SINCE"
# ${SCOPE:+"$SCOPE"}: no empty word when it is unset.
if ! journalctl ${SCOPE:+"$SCOPE"} -u "$UNIT" --since "$SINCE" --no-pager > "$log" 2> "$err"; then
  cat "$err" >&2
  echo "could not read the journal of $where (is this user in systemd-journal?)" >&2
  exit 2
fi
if [ -s "$err" ]; then
  # journalctl exits 0 while warning that it hides what this user may not see.
  cat "$err" >&2
  echo "journalctl warned while reading $where: not reporting it clean" >&2
  exit 2
fi

count=$(grep -cE "$PATTERN" "$log")
if [ "$count" -eq 0 ]; then
  echo "no error lines in $where ($(wc -l < "$log") lines read)"
  exit 0
fi
echo "$count error line(s) in $where; the last $LINES:"
grep -E "$PATTERN" "$log" | tail -n "$LINES"
exit 1
