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
# Options after the ref and sha, from the workflow's dispatch inputs (#282):
#
#   --select EXPR   only the scenarios pytest -k EXPR picks. A part with none of
#                   them passes, saying so, rather than failing on "no tests".
#   --client REF    the nova-client branch, tag or commit (run.sh --client).
#   --run N         the workflow's run number. A failed run's transcripts are
#                   copied to /srv/novatest/logs/runs/N/<part>/ (kept 30 days).
#
# Each is checked against a narrow pattern (nightly_lib.sh) and refused with
# exit 2 otherwise, before the lock is taken or anything is fetched.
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
    local usage="usage: nightly.sh <ref> <sha> [part] [--select EXPR] [--client REF] [--run N]"
    local ref="${1:?$usage}" sha="${2:?$usage}"
    local part="" select="" client="" run="" live repo started pytest_tmp rc=0
    local -a part_args=() run_args=() try_args=()
    # The Actions log shows whole lines only, and -q's row of dots showed
    # nothing for half an hour at a time. -v gives each scenario its line; live
    # logging names it as it starts and streams the hub's own INFO lines (batches,
    # packets, game runs) while it plays, so a long scenario is visibly moving.
    # --durations names the slowest, for when a run grows longer.
    local -a pytest_args=(-v --durations=15 --log-cli-level=INFO
                          "--log-cli-format=%(levelname)s %(name)s: %(message)s")
    live="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    repo="$(cd "$live/../.." && pwd)"
    # shellcheck source=nightly_lib.sh
    source "$live/nightly_lib.sh"

    # The runner may pass anything here through sudo, and a dispatch's inputs
    # are typed by hand: every argument is checked before the lock is taken.
    if [[ ! "$sha" =~ ^[0-9a-f]{7,40}$ ]]; then
        echo "not a commit: $sha" >&2
        exit 2
    fi
    local -a rest=("${@:3}")
    local i=0 arg
    while (( i < ${#rest[@]} )); do
        arg="${rest[i]}"
        case "$arg" in
            --select|--client|--run)
                if (( i + 1 >= ${#rest[@]} )); then
                    echo "$arg needs a value" >&2; echo "$usage" >&2; exit 2
                fi
                local value="${rest[i + 1]}"
                case "$arg" in
                    --select)
                        nightly_valid_select "$value" || {
                            echo "refusing --select '$value': a pytest -k expression of letters, digits, _ . - ( ) [ ] and spaces, not starting with -" >&2
                            exit 2; }
                        select="$value" ;;
                    --client)
                        nightly_valid_ref "$value" || {
                            echo "refusing --client '$value': a nova-client branch, tag or commit name, not starting with -" >&2
                            exit 2; }
                        client="$value" ;;
                    --run)
                        nightly_valid_run "$value" || {
                            echo "refusing --run '$value': a workflow run number" >&2
                            exit 2; }
                        run="$value" ;;
                esac
                (( i += 2 )); continue ;;
            ib-release|ib-trunk|games)
                if [[ -n "$part" || $i -ne 0 ]]; then
                    echo "$usage" >&2; exit 2
                fi
                part="$arg"; part_args=(--part "$part") ;;
            *) echo "not a part or option: $arg (ib-release, ib-trunk or games; --select, --client, --run)" >&2
               echo "$usage" >&2
               exit 2 ;;
        esac
        (( i += 1 ))
    done
    if [[ -n "$client" ]]; then run_args+=(--client "$client"); fi
    if [[ -n "$select" ]]; then pytest_args+=(-k "$select"); fi

    # Under the rig lock before anything moves: a run started by hand may be
    # playing from this checkout right now. run.sh, run below, inherits it.
    # shellcheck source=rig_lock.sh
    source "$live/rig_lock.sh"
    rig_lock "$live/nightly.sh" "$@"
    started=$(date +%s)
    nightly_prune_kept
    # pytest's own temporary folder, where each scenario's hub keeps its dosemu
    # transcripts (nova-data/logs): known, so a failed run can keep them too.
    # Removed by finish(); a run killed outright leaves it in /tmp.
    pytest_tmp=$(mktemp -d "${TMPDIR:-/tmp}/nightly.XXXXXXXX")
    pytest_args+=("--basetemp=$pytest_tmp/work")

    git -C "$repo" fetch -q origin
    if [[ "$ref" != main ]]; then
        try_args=(--try "$sha")
        "$repo/tests/live/run.sh" --setup --try "$sha" "${part_args[@]}" "${run_args[@]}" \
            "${pytest_args[@]}" || rc=$?
        finish "$rc"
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
    "$repo/tests/live/run.sh" --setup "${part_args[@]}" "${run_args[@]}" "${pytest_args[@]}" || rc=$?
    finish "$rc"
}

# Ends the run with run.sh's status $1. Uses main()'s locals (bash's dynamic
# scope): repo, part, select, run, started, pytest_tmp, try_args.
finish() {
    local rc="$1" crc=0
    # pytest's 5 is "no tests ran". With --select in one part, that is fine if
    # another part holds the chosen scenarios (its job plays them), and a
    # failure if none does: a mistyped selection must not turn every job green
    # having played nothing (#282).
    if (( rc == 5 )) && [[ -n "$select" && -n "$part" ]]; then
        "$repo/tests/live/run.sh" "${try_args[@]}" --collect -k "$select" >/dev/null || crc=$?
        case "$crc" in
            0) echo "no scenario of the $part part matches --select '$select': another part plays it, nothing to play here" >&2
               rc=0 ;;
            5) echo "--select '$select' matches no scenario in any part of the suite" >&2
               rc=1 ;;
            *) echo "could not check whether another part holds --select '$select' (exit $crc)" >&2
               rc=1 ;;
        esac
    elif (( rc == 5 )) && [[ -n "$select" ]]; then
        echo "--select '$select' matches no scenario in the suite" >&2
    fi
    if (( rc != 0 )) && [[ -n "$run" ]]; then
        nightly_keep_transcripts "$run" "${part:-all}" "$started" "$pytest_tmp/work"
    fi
    if [[ -n "${pytest_tmp:-}" ]]; then rm -rf -- "$pytest_tmp"; fi
    exit "$rc"
}

main "$@"
exit
