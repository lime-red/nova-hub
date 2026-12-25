# One rig run at a time. Sourced by run.sh and nightly.sh; not run on its own.
#
# Every run restores the same installs and fixtures, so a second one (the
# nightly, say, while someone is trying a branch) would wreck both, and
# nightly.sh must not move the checkout under a run either.
#
#   rig_lock "$0" "$@"
#
# Unless this process is already under the lock (NOVATEST_RIG_LOCKED, which
# survives exec, so --try's tried tree and nightly.sh's run.sh go straight on),
# it runs the script again under flock(1) and exits with its status. It waits
# up to an hour for another run, then gives up, names that run, and exits 75.
#
# The lock is held by the flock process alone. -o keeps it from the script and
# everything the script starts, so a game or IB process left behind by a
# crashed run cannot keep the rig locked: the lock goes when the run's own
# process ends, however it ends. Only a run that is alive and hung can hold it,
# and that is what the message names.
#
# The run is stopped as a whole (#310). The workflow starts it through sudo, so
# the runner may signal only sudo, and sudo passes a TERM on to this shell
# alone: flock, pytest and the games used to play on, still holding the lock.
# So the flock runs in a session of its own, and this shell stops that session
# (and everything descended from it) when it is sent TERM, INT or HUP, or when
# its parent or grandparent goes away without a word. The runner cancels a step
# by killing the step's shell (the grandparent) outright, which leaves sudo
# running and the job waiting on its output for good; sudo itself sent KILL
# vanishes the same way. Under an ssh session started by hand, a dropped
# connection now stops the run too.
RIG_LOCK=${NOVATEST_RIG_LOCK:-/run/lock/novatest-rig.lock}
# How often the watchdog looks for its parent, and how long a stopped run gets
# between TERM and KILL. Seconds; the unit tests shorten them.
RIG_WATCH_SECS=${NOVATEST_RIG_WATCH_SECS:-2}
RIG_GRACE_SECS=${NOVATEST_RIG_GRACE_SECS:-10}
_RIG_SID=""

# Every pid descended from $1, deepest last.
_rig_tree() {
    ps -e -o pid=,ppid= | awk -v root="$1" '
        { kids[$2] = kids[$2] " " $1 }
        END {
            n = split(root, queue, " ")
            for (i = 1; i <= n; i++) {
                m = split(kids[queue[i]], k, " ")
                for (j = 1; j <= m; j++) { queue[++n] = k[j]; print k[j] }
            }
        }'
}

# Stops the run's session $1: TERM to its process group and to every process
# descended from it (a subprocess may have started a session of its own), then
# KILL to whatever is left after the grace period. A process this user may not
# signal (a game run as a node's user, behind its own sudo) is skipped: its sudo
# is in the tree and passes the TERM on.
_rig_stop() {
    local sid="$1" pids left i
    [[ -n "$sid" ]] || return 0
    # One line, single spaces: ps -p takes them comma-joined below.
    # shellcheck disable=SC2046,SC2116
    pids=$(echo "$sid" $(_rig_tree "$sid"))
    echo "stopping the rig run (session $sid)" >&2
    kill -TERM -- "-$sid" 2>/dev/null || true
    # shellcheck disable=SC2086
    kill -TERM $pids 2>/dev/null || true
    for (( i = 0; i < RIG_GRACE_SECS * 4; i++ )); do
        left=$(ps -o pid= -p "${pids// /,}" 2>/dev/null) || left=""
        [[ -n "${left//[[:space:]]/}" ]] || return 0
        sleep 0.25
    done
    kill -KILL -- "-$sid" 2>/dev/null || true
    # shellcheck disable=SC2086
    kill -KILL $left 2>/dev/null || true
}

_rig_ppid() { ps -o ppid= -p "$1" 2>/dev/null | tr -d ' '; }

# Runs "$@" in a session of its own and returns its status. A TERM, INT or HUP
# to this shell, or this shell or its parent being orphaned, stops the session
# first.
_rig_run() {
    local parent grand rc=0 watch
    parent=$(_rig_ppid $$)
    grand=$(_rig_ppid "$parent")
    trap '_rig_stop "$_RIG_SID"; exit 143' TERM
    trap '_rig_stop "$_RIG_SID"; exit 130' INT
    trap '_rig_stop "$_RIG_SID"; exit 129' HUP
    # The explicit <&0: a background job's stdin would otherwise be /dev/null.
    # setsid does not fork here (a background job is never a group leader in a
    # shell without job control), so $! is the session's id.
    setsid "$@" <&0 &
    _RIG_SID=$!
    (
        trap - TERM INT HUP
        while kill -0 "$_RIG_SID" 2>/dev/null; do
            if [[ "$(_rig_ppid $$)" != "$parent" || "$(_rig_ppid "$parent")" != "$grand" ]]; then
                echo "the rig run's parent (pid $parent) or its parent (pid $grand) went away" >&2
                _rig_stop "$_RIG_SID"
                exit 0
            fi
            sleep "$RIG_WATCH_SECS"
        done
    ) &
    watch=$!
    wait "$_RIG_SID" || rc=$?
    kill "$watch" 2>/dev/null || true
    wait "$watch" 2>/dev/null || true
    trap - TERM INT HUP
    _RIG_SID=""
    return "$rc"
}

rig_lock() {
    [[ -z "${NOVATEST_RIG_LOCKED:-}" ]] || return 0
    export NOVATEST_RIG_LOCKED=1
    local rc=0
    _rig_run flock -n -o -E 75 "$RIG_LOCK" "$@" || rc=$?
    if (( rc == 75 )); then
        echo "another rig run holds $RIG_LOCK; waiting for it (up to an hour)" >&2
        rc=0
        _rig_run flock -w 3600 -o -E 75 "$RIG_LOCK" "$@" || rc=$?
        if (( rc == 75 )); then
            echo "gave up waiting for $RIG_LOCK; the run holding it:" >&2
            local fd pid
            for fd in /proc/[0-9]*/fd/*; do
                if [[ "$(readlink "$fd" 2>/dev/null)" == "$RIG_LOCK" ]]; then
                    pid=${fd#/proc/}; pid=${pid%%/*}
                    ps -o pid=,user=,lstart=,args= -p "$pid" 2>/dev/null || true
                    ps -o pid=,user=,lstart=,args= --ppid "$pid" 2>/dev/null || true
                fi
            done | sort -u >&2
        fi
    fi
    exit "$rc"
}
