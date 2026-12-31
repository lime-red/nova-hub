#!/usr/bin/env bash
# Entry point for the live rig. Runs on novatest-hl, as the hub user.
#
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh'
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh --build'
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh --setup'
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh --try my-branch -k ib'
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh --client my-branch -k ib'
#   ssh novatest-hl 'sudo -u novahub-t /srv/novatest/nova-hub/tests/live/run.sh --part ib-release'
#
# --build provisions all six installs and captures pristine fixtures. It is a
# once-per-machine step; every run after that restores from those fixtures.
#
# --setup syncs the rig interpreter from uv.lock: the product's own versions,
# plus the dev and rig groups (pytest, bre-agent), on the Python the repo pins
# (fetched into /srv/novatest/python when the host lacks it). It is exact, so the venv
# holds what the lock says and nothing else. Without it a missing dependency
# surfaces as an ImportError from inside a walk, which reads like a broken test
# rather than a half-built machine, so every run checks first and says plainly
# what to do.
#
# --try REF runs the suite from a pushed branch, tag or commit instead of this
# checkout, which stays on main. REF is checked out (detached) as a git worktree
# at /srv/novatest/try/<REF>, the host-state files git does not carry are linked
# in from here, and that tree's own run.sh is run with the remaining arguments.
# An experiment has to be pushed to gitea to be tried, which is the point: what
# the rig runs is always something the repo has. The venv is shared, so a REF
# whose uv.lock differs from this checkout's gets a warning, not its own.
# Remove a finished one with: git -C /srv/novatest/nova-hub worktree remove <dir>
#
# Every run also readies what the Immortal Barons scenarios play: the latest IB
# release and IB trunk (rig.ib_builds, which downloads or builds them), and
# nova-client at --client REF, default main (rig.nova_client). Pin IB with
# IB_RELEASE=<tag> or IB_TRUNK=<commit> in the environment.
#
# --part PART plays one part of the suite (rig/parts.py): ib-release, ib-trunk
# or games (BRE, Falcon's Eye and the hub's own scenarios). It readies only the
# IB build that part plays, and the nightly runs each part as its own job, so
# IB trunk failing does not fail the IB release (#306). Without it, all three.
#
# --collect lists what the whole suite would play (with -k EXPR, what that
# selects) and plays nothing.
#
# Everything here is leagues 900B, 901B, 900F and 900I on novatest-hl. Nothing in this tree
# touches a production host or a production league number.
set -euo pipefail

LIVE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# One run at a time (rig_lock.sh): this re-runs itself under the rig lock.
# shellcheck source=rig_lock.sh
source "$LIVE_DIR/rig_lock.sh"
rig_lock "$LIVE_DIR/run.sh" "$@"
REPO="$(cd "$LIVE_DIR/../.." && pwd)"
PYTHON="${NOVATEST_PYTHON:-/srv/novatest/venv/bin/python}"
UV="${UV:-$(command -v uv || echo /usr/local/bin/uv)}"

build=0
setup=0
collect=0
try_ref=""
client_ref=main
part=""
args=()
while (( $# )); do
    case "$1" in
        --build) build=1 ;;
        --setup) setup=1 ;;
        --collect) collect=1 ;;
        --try)
            [[ $# -ge 2 ]] || { echo "--try needs a branch, tag or commit" >&2; exit 2; }
            try_ref="$2"; shift ;;
        --client)
            [[ $# -ge 2 ]] || { echo "--client needs a branch, tag or commit" >&2; exit 2; }
            client_ref="$2"; shift ;;
        --part)
            [[ $# -ge 2 ]] || { echo "--part needs ib-release, ib-trunk or games" >&2; exit 2; }
            part="$2"; shift ;;
        *) args+=("$1") ;;
    esac
    shift
done

# --setup (re)makes the interpreter, so only a run without it needs one there.
if [[ ! -x "$PYTHON" ]] && ! (( setup )); then
    echo "no rig interpreter at $PYTHON (set NOVATEST_PYTHON, or run with --setup)" >&2
    exit 1
fi

# The kinds of IB build the run plays (rig/parts.py, which has the same table).
case "$part" in
    "") ib_kinds=(release trunk) ;;
    ib-release) ib_kinds=(release) ;;
    ib-trunk) ib_kinds=(release trunk) ;;
    games) ib_kinds=() ;;
    *) echo "--part $part: not one of ib-release, ib-trunk, games" >&2; exit 2 ;;
esac

TRY_ROOT=/srv/novatest/try
# Not tracked by git, and needed by a tree checked out beside this one.
# (No config.toml: nothing here reads one. The unit suite builds its own from
# config.toml.example, and every live scenario builds a hub with its own.)
HOST_STATE=(frontend/dist dosemu_configs deploy/inventory.yml)

if [[ -n "$try_ref" ]]; then
    if [[ ! -d "$TRY_ROOT" || ! -w "$TRY_ROOT" ]]; then
        echo "$TRY_ROOT is missing or not writable by $(id -un); create it once with:" >&2
        echo "  sudo install -d -o $(id -un) -g $(id -gn) -m 755 $TRY_ROOT" >&2
        exit 1
    fi
    git -C "$REPO" fetch -q origin
    sha=$(git -C "$REPO" rev-parse -q --verify "origin/$try_ref^{commit}" \
          || git -C "$REPO" rev-parse -q --verify "$try_ref^{commit}") \
        || { echo "no branch, tag or commit '$try_ref' on origin" >&2; exit 1; }
    tree="$TRY_ROOT/${try_ref//\//-}"
    if [[ -e "$tree/.git" ]]; then
        # Forced: a try tree is a copy of the repo, never somewhere to edit.
        git -C "$tree" checkout -q --force --detach "$sha"
        git -C "$tree" clean -q -fd
    else
        git -C "$REPO" worktree prune
        git -C "$REPO" worktree add -q --detach "$tree" "$sha"
    fi
    for path in "${HOST_STATE[@]}"; do
        if [[ -e "$REPO/$path" && ! -e "$tree/$path" ]]; then
            ln -s "$REPO/$path" "$tree/$path"
        fi
    done
    if ! cmp -s "$REPO/uv.lock" "$tree/uv.lock"; then
        echo "WARNING: uv.lock differs from $REPO's, and the venv is shared:" >&2
        echo "  the run uses what $PYTHON has, not what $try_ref asks for," >&2
        echo "  unless you pass --setup, which syncs the venv to $try_ref's lock" >&2
    fi
    echo "trying $try_ref at $(git -C "$tree" log -1 --format='%h %s') in $tree" >&2
    if (( build )); then args=(--build "${args[@]}"); fi
    if (( setup )); then args=(--setup "${args[@]}"); fi
    if (( collect )); then args=(--collect "${args[@]}"); fi
    args=(--client "$client_ref" "${args[@]}")
    if [[ -n "$part" ]]; then args=(--part "$part" "${args[@]}"); fi
    exec "$tree/tests/live/run.sh" "${args[@]}"
fi

# The checkout itself is meant to track main, with experiments going through
# --try. Say so when it has fallen behind, rather than test stale code quietly.
# A detached HEAD is a --try tree, which is behind on purpose.
if git -C "$REPO" symbolic-ref -q HEAD >/dev/null && git -C "$REPO" fetch -q origin 2>/dev/null; then
    behind=$(git -C "$REPO" rev-list --count HEAD..origin/main 2>/dev/null || echo 0)
    if (( behind > 0 )); then
        echo "WARNING: $REPO is $behind commit(s) behind origin/main" >&2
        echo "  update it with: git -C $REPO pull --ff-only" >&2
    fi
fi

if (( setup )); then
    # The product's locked versions plus the dev and rig groups (pyproject.toml).
    # --frozen: install the lock as committed, never re-resolve it here.
    if [[ ! -x "$UV" ]]; then
        echo "no uv at $UV (set UV, or install it to /usr/local/bin)" >&2
        exit 1
    fi
    # The Python itself (.python-version, #314) is uv's to fetch when the host
    # lacks it, and uv's own store is under the rig owner's private home, where
    # the node users could not run it through sudo -u. So it goes in a shared
    # store, made once by root.
    store="${NOVATEST_PYTHON_STORE:-/srv/novatest/python}"
    if [[ ! -d "$store" || ! -w "$store" ]]; then
        echo "no shared Python store at $store that $(id -un) can write. Make it once with:" >&2
        echo "  sudo install -d -o $(id -un) -g $(id -gn) -m 755 $store" >&2
        exit 1
    fi
    venv="$(dirname "$(dirname "$PYTHON")")"
    # On another Python, uv rebuilds a venv by deleting its folder, which takes
    # write access to the parent: /srv/novatest is root's, so the delete fails
    # after emptying it (2026-12-31). Remake it in place instead.
    want=$(tr -d '[:space:]' < "$REPO/.python-version" 2>/dev/null || true)
    have=$("$PYTHON" -c 'import platform; print(platform.python_version())' 2>/dev/null || true)
    if [[ -n "$want" && "$have" != "$want" && "$have" != "$want".* ]]; then
        # Only ever a venv, or the empty folder a failed rebuild left.
        if [[ ! -f "$venv/pyvenv.cfg" && -n "$(ls -A "$venv" 2>/dev/null)" ]]; then
            echo "not remaking $venv on Python $want: it is not a venv (no pyvenv.cfg)" >&2
            exit 1
        fi
        # Fetched before anything is deleted: a failed download leaves the
        # working venv as it was (F4 on #380). A failure after the delete
        # leaves it empty, which the next --setup remakes.
        UV_PYTHON_INSTALL_DIR="$store" "$UV" python install "$want"
        echo "remaking $venv on Python $want (it has ${have:-no working Python})" >&2
        mkdir -p "$venv"
        find "$venv" -mindepth 1 -delete
        UV_PYTHON_INSTALL_DIR="$store" "$UV" venv --allow-existing --python "$want" "$venv"
    fi
    UV_PYTHON_INSTALL_DIR="$store" UV_PROJECT_ENVIRONMENT="$venv" \
        "$UV" sync --project "$REPO" --frozen --group dev --group rig
    # A venv built afresh takes the umask's modes: every node user runs it.
    chmod -R a+rX "$store" "$venv"
    real=$(readlink -f "$PYTHON")
    d="$real"
    while :; do
        mode=$(stat -c %a "$d")
        if (( ! ( 8#$mode & 1 ) )); then
            echo "the rig interpreter $real is out of the node users' reach: $d is mode $mode" >&2
            exit 1
        fi
        [[ "$d" == / ]] && break
        d=$(dirname "$d")
    done
fi

# --collect: only list what the whole suite (every part) would play, with the
# rest of the arguments (a -k selection, say). Nothing is set up or played:
# nightly.sh asks this when a part's selection matched nothing, to tell a
# scenario that lives in another part from one that exists nowhere (#282).
if (( collect )); then
    cd /tmp
    exec env NOVATEST_RIG=1 PYTHONUNBUFFERED=1 "$PYTHON" -m pytest "$REPO/tests/live" \
        -p no:cacheprovider -W ignore::DeprecationWarning --collect-only -q "${args[@]}"
fi

# sr_harness drives the games (and brings pyte, its screen emulator), and
# bre_agent is what player.py asks for decisions. The rig venv is built once per
# machine, so a rebuilt or fresh host is exactly where they go missing.
missing=$("$PYTHON" - <<'EOF'
import importlib.util
print(" ".join(m for m in ("sr_harness", "pyte", "bre_agent")
                if importlib.util.find_spec(m) is None))
EOF
)
if [[ -n "$missing" ]]; then
    echo "rig interpreter $PYTHON is missing: $missing" >&2
    echo "sync the rig interpreter with: $0 --setup" >&2
    exit 1
fi

# A pristine fixture is only pristine on the day it was captured: the games
# number packets by game day, so yesterday's fixture restores to a game whose
# next packet is .002. Rebuild rather than let every scenario fail on arithmetic.
if (( ! build )) && ! "$PYTHON" - "$LIVE_DIR" <<'EOF'
import sys
sys.path.insert(0, sys.argv[1])
from rig import fixtures
sys.exit(1 if fixtures.stale() else 0)
EOF
then
    echo "fixtures are not from today - rebuilding (this takes a few minutes)" >&2
    build=1
fi

if (( build )); then
    # Provisioning drives each node as its own unix user, so this needs the rig
    # owner's passwordless sudo. Fixtures are captured from trees that have never
    # processed a packet.
    ( cd "$LIVE_DIR" && "$PYTHON" -m rig.build )
fi

# Immortal Barons: the builds this run plays, and the client that syncs the
# boards. A build that cannot be had is recorded, and its scenarios fail saying
# why, so neither step stops the BRE and FE scenarios from running. The games
# part plays no IB build, so it readies neither. In an IB part, though, the IB
# scenarios are the whole job: rig.ib_builds failing outright (rather than
# recording a broken build, which it does and returns 0) would leave them
# skipped or playing an older build into a green job, so it stops the run.
if (( ${#ib_kinds[@]} )); then
    ( cd "$LIVE_DIR" && "$PYTHON" -m rig.ib_builds "${ib_kinds[@]}" ) || {
        rc=$?
        if [[ -n "$part" ]]; then
            echo "rig.ib_builds failed (exit $rc): cannot play the $part part" >&2
            exit "$rc"
        fi
        echo "WARNING: rig.ib_builds failed; the IB scenarios will say why" >&2
    }
    # A client that cannot be checked out leaves the previous one in place, and
    # the IB scenarios would pass against it. Where that would be a wrong
    # answer, stop: in a part (the nightly's jobs), or when a client other than
    # main was asked for (#282).
    ( cd "$LIVE_DIR" && "$PYTHON" -m rig.nova_client "$client_ref" ) || {
        rc=$?
        if [[ -n "$part" || "$client_ref" != main ]]; then
            echo "rig.nova_client failed (exit $rc): cannot play with nova-client $client_ref" >&2
            exit "$rc"
        fi
        echo "WARNING: rig.nova_client failed; the IB scenarios cannot sync" >&2
    }
fi

# pytest is run from /tmp: the repo is read-only to the node users and pytest
# wants somewhere to write its cache.
cd /tmp
# "${args[@]}", not "${args[@]:-}". On an empty array the :- form expands to one
# EMPTY STRING rather than to nothing, and pytest reads that as a second path to
# collect -- which, from here, is /tmp. It then walked /tmp/pulse-* and
# /tmp/systemd-private-*, set rootdir to /, and died with six PermissionError
# collection errors before running a single test. Passing any argument at all,
# even -q, hid it, so the plain no-argument invocation documented at the top of
# this file was the only one that failed. ${args[@]} on an empty array expands
# to nothing under set -u on bash 4.4+ (the rig is on 5.2).
# PYTHONUNBUFFERED: under the nightly, stdout is a pipe, and a block buffer
# would hold finished scenarios back from the Actions log.
exec env NOVATEST_RIG=1 NOVATEST_PART="$part" PYTHONUNBUFFERED=1 "$PYTHON" -m pytest "$REPO/tests/live" \
    -p no:cacheprovider -W ignore::DeprecationWarning "${args[@]}"
