# Helpers for nightly.sh. Sourced, not run; tests/test_nightly_inputs.py
# checks them on any Linux box.
#
# nightly.sh is the one command the rig's Actions runner may run as novahub-t,
# and what a workflow_dispatch types into its inputs reaches it as arguments
# (#282). So every value is checked against a narrow pattern here, before it
# goes anywhere, and the scripts pass each one on as a single word, never
# through a shell that could split or expand it.

# Where the rig's dosemu transcripts and game logs land (rig/layout.py LOGS).
NIGHTLY_LOGS=${NOVATEST_LOGS:-/srv/novatest/logs}
# Kept copies of failed runs' transcripts are removed after this many days.
NIGHTLY_KEEP_DAYS=30

# A pytest -k expression: names, and/or/not, parentheses, and the brackets,
# dots and dashes of a parametrized id such as [release-v0.3.1]. Spaces are
# allowed ("ib and not trunk") and the value stays one argument. No quotes, no
# shell punctuation, and no leading dash, so it can never be read as an option
# by run.sh or pytest.
nightly_valid_select() {
    local value="$1" re='^[A-Za-z0-9_(][][A-Za-z0-9_.() -]*$'
    (( ${#value} <= 200 )) && [[ "$value" =~ $re ]]
}

# A nova-client branch, tag or commit: a plain git ref name. It must start with
# a letter, digit or underscore (never a dash), and may not hold "..", "//",
# "/." or "@{", or end in "/", "." or ".lock", the forms git refuses anyway.
nightly_valid_ref() {
    local value="$1" re='^[A-Za-z0-9_][A-Za-z0-9_./-]*$'
    (( ${#value} <= 100 )) || return 1
    [[ "$value" =~ $re ]] || return 1
    case "$value" in
        *..*|*//*|*/.*|*@\{*|*/|*.|*.lock) return 1 ;;
    esac
}

# The workflow's run number, which names the folder a failed run's transcripts
# are kept in.
nightly_valid_run() {
    local re='^[1-9][0-9]{0,9}$'
    [[ "$1" =~ $re ]]
}

# Copies every transcript and log written since $3 (seconds since the epoch)
# to a new folder under $NIGHTLY_LOGS/runs/<run $1>/<part $2>/, so the next run
# cannot overwrite them before anyone reads them. Each attempt gets its own
# folder: a rerun of the workflow keeps its run number. $4, if given, is
# pytest's --basetemp: the scenarios' hubs keep their own dosemu transcripts
# under it (nova-data/logs), and those are copied too, under pytest/. A file
# this user cannot read is reported and skipped; nothing here fails the run.
nightly_keep_transcripts() {
    local run="$1" part="$2" since="$3" basetemp="${4:-}" dest count
    if ! mkdir -p "$NIGHTLY_LOGS/runs/$run/$part" \
            || ! dest=$(mktemp -d "$NIGHTLY_LOGS/runs/$run/$part/attempt.XXXXXXXX"); then
        echo "WARNING: could not create a folder under $NIGHTLY_LOGS/runs/$run/$part; the transcripts are not kept" >&2
        return 0
    fi
    chmod 755 "$dest" || true
    # Its age is what the 30 days count from.
    touch "$NIGHTLY_LOGS/runs/$run" || true
    ( cd "$NIGHTLY_LOGS" && find . -path ./runs -prune -o -type f -newermt "@$since" -print0 \
        | xargs -0r cp --parents --preserve=timestamps -t "$dest" -- ) \
        || echo "WARNING: some transcripts could not be copied to $dest" >&2
    if [[ -n "$basetemp" && -d "$basetemp" ]]; then
        mkdir -p "$dest/pytest" \
            && ( cd "$basetemp" && find . -path '*/nova-data/logs/*' -type f -print0 \
                 | xargs -0r cp --parents --preserve=timestamps -t "$dest/pytest" -- ) \
            || echo "WARNING: some of the hubs' transcripts could not be copied to $dest/pytest" >&2
    fi
    count=$(find "$dest" -type f | wc -l)
    echo "kept $count transcript(s) of this failed run in $dest" >&2
}

# Removes kept runs older than NIGHTLY_KEEP_DAYS. Called on every run, so old
# copies go even through a month with no failures.
nightly_prune_kept() {
    [[ -d "$NIGHTLY_LOGS/runs" ]] || return 0
    find "$NIGHTLY_LOGS/runs" -mindepth 1 -maxdepth 1 -type d -mtime "+$NIGHTLY_KEEP_DAYS" \
        -exec rm -rf -- {} + 2>/dev/null \
        || echo "WARNING: could not prune every old run in $NIGHTLY_LOGS/runs" >&2
}
