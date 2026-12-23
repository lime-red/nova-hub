#!/usr/bin/env bash
# The nightly live-rig run, as the live-rig workflow starts it on novatest-hl.
#
#   sudo -n -u novahub-t /srv/novatest/nova-hub/tests/live/nightly.sh main <sha>
#   sudo -n -u novahub-t /srv/novatest/nova-hub/tests/live/nightly.sh my-branch <sha>
#   sudo -n -u novahub-t /srv/novatest/nova-hub/tests/live/nightly.sh main <sha> ib-release
#
# A third argument plays one part of the suite (run.sh --part): ib-release,
# ib-trunk or games. The workflow runs each as its own job (#306).
#
# On main, it moves the rig checkout forward to <sha> (fast-forward only) and
# runs the suite from it, with --setup so the venv follows the new uv.lock.
# Anything else (a workflow run dispatched on a branch) runs through --try at
# <sha>, so the checkout stays on main.
#
# This is the one command the runner's user may run as novahub-t (see
# tests/live/runner/). It pulls the file it is read from, so everything below
# is inside main(): bash has parsed the whole function before git rewrites it.
set -euo pipefail

main() {
    local ref="${1:?usage: nightly.sh <ref> <sha> [part]}" sha="${2:?usage: nightly.sh <ref> <sha> [part]}"
    local part="${3:-}" live repo
    local -a part_args=()
    # The Actions log shows whole lines only, and -q's row of dots showed
    # nothing for half an hour at a time. -v gives each scenario its line; live
    # logging names it as it starts and streams the hub's own INFO lines (batches,
    # packets, game runs) while it plays, so a long scenario is visibly moving.
    # --durations names the slowest, for when a run grows longer.
    local -a pytest_args=(-v --durations=15 --log-cli-level=INFO
                          "--log-cli-format=%(levelname)s %(name)s: %(message)s")
    live="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    repo="$(cd "$live/../.." && pwd)"
    # Under the rig lock before anything moves: a run started by hand may be
    # playing from this checkout right now. run.sh, exec'd below, keeps it.
    # shellcheck source=rig_lock.sh
    source "$live/rig_lock.sh"
    rig_lock "$live/nightly.sh" "$@"
    if [[ ! "$sha" =~ ^[0-9a-f]{7,40}$ ]]; then
        echo "not a commit: $sha" >&2
        exit 2
    fi
    # The runner may pass anything here through sudo: only a known part goes on.
    case "$part" in
        "") ;;
        ib-release|ib-trunk|games) part_args=(--part "$part") ;;
        *) echo "not a part: $part (ib-release, ib-trunk or games)" >&2; exit 2 ;;
    esac
    if (( $# > 3 )); then
        echo "usage: nightly.sh <ref> <sha> [part]" >&2
        exit 2
    fi

    git -C "$repo" fetch -q origin
    if [[ "$ref" != main ]]; then
        exec "$repo/tests/live/run.sh" --setup --try "$sha" "${part_args[@]}" "${pytest_args[@]}"
    fi

    local branch
    branch=$(git -C "$repo" symbolic-ref -q --short HEAD || echo "(detached)")
    if [[ "$branch" != main ]]; then
        echo "STOP: $repo is on $branch, not main; it is meant to track main" >&2
        exit 1
    fi
    if ! git -C "$repo" diff --quiet HEAD --; then
        echo "STOP: $repo has local changes to tracked files:" >&2
        git -C "$repo" status --short --untracked-files=no >&2
        exit 1
    fi
    # The run tests the commit the workflow was started for. Main may have
    # moved on since; that commit gets its own run.
    git -C "$repo" merge -q --ff-only "$sha"
    echo "rig checkout at $(git -C "$repo" log -1 --format='%h %s')" >&2
    exec "$repo/tests/live/run.sh" --setup "${part_args[@]}" "${pytest_args[@]}"
}

main "$@"
exit
