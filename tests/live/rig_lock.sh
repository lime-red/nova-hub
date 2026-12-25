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
# it takes the lock, runs the script again under it and exits with its status.
# It waits up to an hour for another run, then gives up, names that run, and
# exits 75.
#
# The lock is held by this shell alone, the run's supervisor. The run is
# started with the lock's descriptor closed, so a game or IB process left
# behind by a crashed run cannot keep the rig locked. The lock goes when the
# supervisor ends, which is when the run has ended or been stopped, never while
# a stopped run's processes are still dying. Only a run that is alive and hung
# can hold it, and that is what the message names.
#
# The run is stopped as a whole (#310). The workflow starts it through sudo, so
# the runner may signal only sudo, and sudo passes a TERM on to this shell
# alone: flock, pytest and the games used to play on, still holding the lock.
# So the run goes in a session of its own, and this shell stops that session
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
# KILL to whatever is left after the grace period. A game running as a node's
# user (behind its own sudo, which is in the tree and passes the TERM on) is
# sent its KILL through sudo as that user, which the rig user may do.
# Prints those of the pids given that still run. A zombie (state Z) has exited
# and holds no descriptor, so not the lock either: it counts as gone. In a
# container whose PID 1 reaps nothing, the killed run's orphans stay zombies
# for good, and waiting on them never ended (PR #316, CI on a4e1f65).
_rig_alive() {
    ps -o pid=,stat= -p "${1// /,}" 2>/dev/null | awk '$2 !~ /^Z/ { print $1 }'
}

_rig_stop() {
    local sid="$1" pids left i pid uid owner me
    [[ -n "$sid" ]] || return 0
    # One line, single spaces: ps -p takes them comma-joined below.
    # shellcheck disable=SC2046,SC2116
    pids=$(echo "$sid" $(_rig_tree "$sid"))
    echo "stopping the rig run (session $sid)" >&2
    kill -TERM -- "-$sid" 2>/dev/null || true
    # shellcheck disable=SC2086
    kill -TERM $pids 2>/dev/null || true
    for (( i = 0; i < RIG_GRACE_SECS * 4; i++ )); do
        left=$(_rig_alive "$pids")
        [[ -n "${left//[[:space:]]/}" ]] || return 0
        sleep 0.25
    done
    echo "the rig run outlived TERM by ${RIG_GRACE_SECS}s; sending KILL" >&2
    kill -KILL -- "-$sid" 2>/dev/null || true
    # By uid: ps cuts a long user name (novahub-t) to "novahub+".
    me=$(id -u)
    for pid in $left; do
        uid=$(ps -o uid= -p "$pid" 2>/dev/null | tr -d ' ')
        [[ -n "$uid" ]] || continue
        if [[ "$uid" == "$me" ]]; then
            kill -KILL "$pid" 2>/dev/null || true
            continue
        fi
        owner=$(getent passwd "$uid" | cut -d: -f1)
        if [[ "$owner" =~ ^node[0-9][0-9]$ ]]; then
            sudo -n -u "$owner" -- kill -KILL "$pid" 2>/dev/null || true
        fi
    done
    # KILL is delivered at once, but a process is gone only when it has exited:
    # wait for that, however long, so the lock is never freed under a dying
    # game. One stuck in the kernel (state D) keeps the rig locked until it
    # goes, and is named every minute; a waiting run's "gave up" names it too.
    i=0
    while :; do
        left=$(_rig_alive "$pids")
        [[ -n "${left//[[:space:]]/}" ]] || return 0
        if (( i % 240 == 0 )); then
            echo "WARNING: still running after KILL; the rig stays locked until they exit:" >&2
            # shellcheck disable=SC2086
            ps -o pid=,user=,stat=,args= -p "$(echo $left | tr ' ' ,)" >&2 || true
        fi
        (( i += 1 ))
        sleep 0.25
    done
}

_rig_ppid() { ps -o ppid= -p "$1" 2>/dev/null | tr -d ' '; }

# Runs "$@" in a session of its own, with descriptor $1 (the lock) closed, and
# returns its status. $2 and $3 are this shell's parent and grandparent as they
# were when rig_lock started. A TERM, INT or HUP to this shell, or this shell or its
# parent being orphaned, stops the session first, and this returns (or exits)
# only once the stop is over.
_rig_run() {
    local lock_fd="$1" parent="$2" grand="$3" rc=0 watch
    shift 3
    trap '_rig_stop "$_RIG_SID"; exit 143' TERM
    trap '_rig_stop "$_RIG_SID"; exit 130' INT
    trap '_rig_stop "$_RIG_SID"; exit 129' HUP
    # The explicit <&0: a background job's stdin would otherwise be /dev/null.
    # setsid does not fork here (a background job is never a group leader in a
    # shell without job control), so $! is the session's id.
    setsid "$@" <&0 {lock_fd}>&- &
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
    # Not killed: if it is stopping the run, the lock must stay held until it
    # has finished. Otherwise it sees the run gone and ends within a beat.
    wait "$watch" 2>/dev/null || true
    trap - TERM INT HUP
    _RIG_SID=""
    return "$rc"
}

rig_lock() {
    [[ -z "${NOVATEST_RIG_LOCKED:-}" ]] || return 0
    export NOVATEST_RIG_LOCKED=1
    local rc=0 lock_fd parent grand deadline
    # Taken now: a run cancelled while it waits for the lock must not start.
    parent=$(_rig_ppid $$)
    grand=$(_rig_ppid "$parent")
    exec {lock_fd}>>"$RIG_LOCK" || exit 1
    flock -n -E 75 "$lock_fd" || rc=$?
    if (( rc == 75 )); then
        echo "another rig run holds $RIG_LOCK; waiting for it (up to an hour)" >&2
        # Polled rather than flock -w, to see a cancel (the step shell or sudo
        # gone) while waiting. A signal ends this shell, which holds nothing yet.
        deadline=$(( SECONDS + 3600 ))
        while (( rc == 75 && SECONDS < deadline )); do
            if [[ "$(_rig_ppid $$)" != "$parent" || "$(_rig_ppid "$parent")" != "$grand" ]]; then
                echo "cancelled while waiting for $RIG_LOCK: not starting" >&2
                exit 143
            fi
            sleep "$RIG_WATCH_SECS"
            rc=0
            flock -n -E 75 "$lock_fd" || rc=$?
        done
        if (( rc == 75 )); then
            echo "gave up waiting for $RIG_LOCK; the run holding it:" >&2
            local fd pid
            for fd in /proc/[0-9]*/fd/*; do
                if [[ "$(readlink "$fd" 2>/dev/null)" == "$RIG_LOCK" ]]; then
                    pid=${fd#/proc/}; pid=${pid%%/*}
                    [[ "$pid" != "$$" ]] || continue
                    ps -o pid=,user=,lstart=,args= -p "$pid" 2>/dev/null || true
                    ps -o pid=,user=,lstart=,args= --ppid "$pid" 2>/dev/null || true
                fi
            done | sort -u >&2
        fi
    fi
    (( rc == 0 )) || exit "$rc"
    # Again now the lock is ours: a cancel may have come during the last sleep.
    # From here on the watchdog looks, from the moment the run starts.
    if [[ "$(_rig_ppid $$)" != "$parent" || "$(_rig_ppid "$parent")" != "$grand" ]]; then
        echo "cancelled while waiting for $RIG_LOCK: not starting" >&2
        exit 143
    fi
    _rig_run "$lock_fd" "$parent" "$grand" "$@" || rc=$?
    exit "$rc"
}
