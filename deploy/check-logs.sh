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
# An error line is an entry journald holds at priority err or worse, which the
# hub and uvicorn mark since #323, or one holding these words: loguru's
# "| ERROR |" and "| CRITICAL |", uvicorn's "ERROR:", and a Python traceback.
# The words stay for what no logger writes, such as the interpreter's own
# traceback when the app fails to import, and for a hub from before #323.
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
found=$(mktemp) || { rm -f "$log"; exit 2; }
err=$(mktemp) || { rm -f "$log" "$found"; exit 2; }
trap 'rm -f "$log" "$found" "$err"' EXIT
where="$UNIT${SCOPE:+ (user unit)} since $SINCE"
command -v python3 > /dev/null || { echo "check-logs.sh needs python3 to read the journal" >&2; exit 2; }

# One read, each entry's priority with its message (#391 F1): two reads could
# disagree on what --since meant, or miss an entry written between them.
# ${SCOPE:+"$SCOPE"}: no empty word when it is unset.
if ! journalctl ${SCOPE:+"$SCOPE"} -u "$UNIT" --since "$SINCE" -o json --all \
    --output-fields=PRIORITY,MESSAGE --no-pager > "$log" 2> "$err"; then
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

# The error entries, in order, as "time message". The pattern goes by the
# environment, never a command line (see the top of this file).
PATTERN="$PATTERN" python3 -I - "$log" > "$found" << 'PY' || { echo "could not parse the journal of $where" >&2; exit 2; }
import json, os, re, sys
from datetime import datetime, timezone
pattern = re.compile(os.environ["PATTERN"])
with open(sys.argv[1], encoding="utf-8", errors="replace") as entries:
    for line in entries:
        if not line.strip():
            continue
        entry = json.loads(line)
        message = entry.get("MESSAGE", "")
        if isinstance(message, list):   # journald's form for one with control bytes
            message = bytes(message).decode("utf-8", "replace")
        elif message is None:
            message = ""
        try:
            priority = int(entry.get("PRIORITY", 6))
        except (TypeError, ValueError):
            priority = 6
        if priority <= 3 or pattern.search(message):
            stamp = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1e6,
                                           timezone.utc).astimezone()
            print(stamp.strftime("%Y-%m-%d %H:%M:%S"), message)
PY
read_count=$(grep -c . "$log" || true)
count=$(wc -l < "$found" | tr -d ' ')
if [ "$count" -eq 0 ]; then
  echo "no error lines in $where ($read_count lines read)"
  exit 0
fi
echo "$count error line(s) in $where; the last $LINES:"
tail -n "$LINES" "$found"
exit 1
