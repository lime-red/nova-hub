#!/bin/sh
# Deploy nova-hub. The same script on every host (#126).
#
#   deploy.sh                 show what is running and what is available
#   deploy.sh v0.13.0         pin this hub to a tag (production, the test hub)
#   deploy.sh --ref <ref>     pin to a branch or commit instead (the test hub)
#   deploy.sh --here          build what is checked out, in place, and restart (dev)
#
# Every host lays the hub out the same way under the service user's home:
# ~/nova-hub for the code and ~/nova-data for the data. Set NOVA_HUB_DIR or
# NOVA_HUB_DATA to point elsewhere.
#
# A pinned hub sits on a detached HEAD, never on a branch. A branch moves under
# you; a tag does not, so what is running is whatever someone last chose
# deliberately. Pinning does everything except restart: git delivers source,
# not a deployment, so the venv is synced, the frontend rebuilt (dist is not in
# git) and migrations applied here. The restart stays a separate, human
# decision.
#
# --here is for a working tree someone is editing (dev). It checks nothing out
# and does not care whether the tree is clean. It syncs the venv with the dev
# tools included (removing nothing the lock lacks), rebuilds, migrates, and
# restarts the hub's user unit if there is one.
#
# A pinned deploy is run from a copy outside the tree (~/deploy.sh): checking
# out a new version rewrites deploy/deploy.sh under the shell reading it.
#
# A tag's frontend is built by CI (.gitea/workflows/release.yml, after its gate) and
# fetched from gitea's package registry, checked before anything moves (#227):
# novahub-vtr hasn't the memory to type-check it. --ref and --here build it
# here, and so does a tag with NOVA_HUB_BUILD_FRONTEND=1. Either way the new
# dist replaces the old only once it is complete.
set -e
# The database backup this makes holds every client's secret hash: the
# hub's user only, like the database itself.
umask 077
LIVE=${NOVA_HUB_DIR:-$HOME/nova-hub}
DATA=${NOVA_HUB_DATA:-$HOME/nova-data}
STAMP=$(date +%Y%m%d-%H%M%S)
ROLLBACK_FILE=$HOME/deploy-rollback-commit.txt
# The commit the last pinned deploy finished, every step through validation.
# The checkout comes early, so HEAD alone says only that one started (#381).
DEPLOYED_FILE=$HOME/deploy-deployed-commit.txt
# A deploy that has started changing the live hub, and not finished, leaves
# four lines here: the commit to roll back to, its phase ("prepared", then
# "migrating" once alembic starts), its backup's stamp, and the database it
# backed up. Attempts until one finishes keep its rollback commit. Before
# migrations they take a fresh backup (the database is untouched, and the hub
# still running takes writes); after, they keep the one from before migrating,
# as a second backup would be of a database already migrated (#381).
PENDING_FILE=$DATA/.nova-hub-deploy-pending
# How many of this script's own database backups to keep. The newest is the one
# a rollback would use; the rest are there for the case where a fault is noticed
# a deploy or two late.
KEEP_BACKUPS=3
# uv and pnpm are not always on a non-interactive shell's PATH: look where
# each host keeps them. Prints nothing if the tool is nowhere, and always
# succeeds: under set -e, a failing UV=$(find_tool uv) ended the script there,
# with exit 1 and no message, before the STOP below could say which (#212).
TOOL_PLACES='$HOME/.local/bin, /usr/local/bin, /usr/bin'
find_tool() {
  command -v "$1" 2>/dev/null && return 0
  for candidate in "$HOME/.local/bin/$1" "/usr/local/bin/$1" "/usr/bin/$1"; do
    [ -x "$candidate" ] && { echo "$candidate"; return 0; }
  done
  return 0
}
UV=$(find_tool uv)
PNPM=$(find_tool pnpm)
FRONTEND_PACKAGES=${NOVA_HUB_FRONTEND_PACKAGES:-https://gitea-hl.taild204f.ts.net/api/packages/lime/generic/nova-hub-frontend}
FRONTEND_STAGE=
cleanup_stage() { [ -n "$FRONTEND_STAGE" ] && rm -rf "$FRONTEND_STAGE"; return 0; }
trap cleanup_stage EXIT

# Runs one step, shows the end of what it printed, and stops the deploy if it
# failed. A step piped into tail would hide its failure from set -e.
step() {
  step_log=$(mktemp)
  if "$@" > "$step_log" 2>&1; then
    tail -n 12 "$step_log"; rm -f "$step_log"
  else
    tail -n 40 "$step_log"; rm -f "$step_log"
    echo "STOP: this step failed: $*"
    exit 1
  fi
}

MODE=show
RESUMING=no
TARGET=
case "$1" in
  "") ;;
  --here) MODE=here ;;
  --ref)
    [ -n "$2" ] || { echo "--ref needs a branch or commit"; exit 2; }
    MODE=ref; TARGET=$2 ;;
  -*) echo "Usage: deploy.sh [<tag> | --ref <branch|commit> | --here]"; exit 2 ;;
  *) MODE=tag; TARGET=$1 ;;
esac

if [ "$MODE" != show ]; then
  # One deploy at a time (#387): the records below assume no other deploy
  # is reading or writing them. Held on fd 9 until this script exits.
  exec 9> "$HOME/.nova-hub-deploy.lock"
  if ! flock -n 9; then
    echo "STOP: another nova-hub deploy is running (it holds $HOME/.nova-hub-deploy.lock)."
    echo "Nothing has changed."
    exit 1
  fi
  # A deploy that wrote its finished record and was stopped before removing
  # its pending one did finish: the finished record wins. An attempt in
  # progress never has both, as it removes the finished record before
  # writing its pending one.
  if [ -f "$DEPLOYED_FILE" ] && [ -f "$PENDING_FILE" ]; then
    rm -f "$PENDING_FILE"
  fi
fi

cd "$LIVE"

if [ "$MODE" = tag ] || [ "$MODE" = ref ]; then
  SELF=$(readlink -f "$0")
  case "$SELF" in
    "$(readlink -f "$LIVE")"/*)
      echo "STOP: run a pinned deploy from a copy outside the tree, not $SELF:"
      echo "  cp $LIVE/deploy/deploy.sh ~/deploy.sh && ~/deploy.sh $*"
      exit 1 ;;
  esac
fi

current_version() {
  .venv/bin/python -c "from backend.core.version import __version__; print(__version__)" 2>/dev/null || echo "unknown"
}

# The Python for the work before the venv is synced: reading config.toml and
# backing up the database. The venv's, if it runs; else one uv knows (the
# pinned one, from .python-version), else the host's. A venv whose rebuild
# was cut short has no interpreter, and every retry used to stop here,
# before uv could rebuild it (#390). Prints nothing if none has tomllib
# and sqlite3.
tool_python() {
  for candidate in .venv/bin/python \
      "$([ -n "$UV" ] && "$UV" python find 2>/dev/null || true)" \
      "$(command -v python3 || true)"; do
    [ -n "$candidate" ] || continue
    if "$candidate" -c "import sqlite3, tomllib" > /dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 0
}

# The database is wherever config.toml says, not assumed.
database_path() {
  "$PY" - <<'EOF'
import tomllib
from pathlib import Path
with open("config.toml", "rb") as f:
    path = Path(tomllib.load(f)["database"]["path"])
print(path if path.is_absolute() else Path.cwd() / path)
EOF
}

# sqlite3's own backup and integrity check, through Python: the sqlite3 CLI is
# not on every host.
db_backup() {
  "$PY" -c "
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
" "$1" "$2"
}
db_integrity() {
  "$PY" -c "
import sqlite3, sys
from pathlib import Path
# as_uri() escapes the path: a literal '#' or '?' in it would end a URI's path (#414).
uri = Path(sys.argv[1]).absolute().as_uri() + '?mode=ro'
print(sqlite3.connect(uri, uri=True).execute('pragma integrity_check').fetchone()[0])
" "$1"
}

# What `uv sync` would remove or downgrade, from its --dry-run listing
# (" - name==old" and " + name==new"). v0.7.0's lock would have quietly
# downgraded cryptography and certifi on production; this is that check.
venv_losses() {
  awk '
    $1 == "-" { split($2, a, "=="); old[a[1]] = a[2] }
    $1 == "+" { split($2, a, "=="); new[a[1]] = a[2] }
    END {
      for (p in old) {
        if (!(p in new)) { print "  removes   " p " " old[p]; continue }
        cmd = "printf \"%s\\n%s\\n\" \"" old[p] "\" \"" new[p] "\" | sort -V | head -1"
        cmd | getline lowest; close(cmd)
        if (lowest == new[p] && new[p] != old[p]) print "  downgrades " p " " old[p] " -> " new[p]
      }
    }'
}

echo "=== running now ==="
git log --oneline -1
echo "version:  $(current_version)"
if git symbolic-ref -q HEAD > /dev/null; then
  echo "pinned:   NO -- on branch $(git rev-parse --abbrev-ref HEAD)"
else
  echo "pinned:   $(git describe --tags --exact-match 2>/dev/null || echo 'detached, not at a tag')"
fi

if [ "$MODE" = show ]; then
  echo
  echo "=== tags available (fetching) ==="
  timeout 120 git fetch --tags --quiet origin || echo "(fetch failed -- showing what is cached)"
  git tag -l 'v*' | sort -V | tail -10
  echo
  echo "Usage: deploy.sh [<tag> | --ref <branch|commit> | --here]"
  exit 0
fi

# Chosen only by a deploy: the status view above needs no Python (#395 F1).
PY=$(tool_python)
if [ -z "$PY" ]; then
  echo "STOP: no Python with tomllib and sqlite3 here: not the venv's, not uv's, not python3."
  echo "Nothing has changed."
  exit 1
fi
[ "$PY" = .venv/bin/python ] || echo "the venv has no working Python: using $PY until it is synced"

DB=$(database_path)
# alembic migrates NOVA_HUB_DB_URL ahead of config.toml (alembic/env.py), and
# this script backs up and checks config.toml's database: one left set from a
# rehearsal would have it back up one database and migrate another (#392).
if [ -n "${NOVA_HUB_DB_URL:-}" ]; then
  # Not its value: a URL can carry a password, and this output is journalled.
  echo "STOP: NOVA_HUB_DB_URL is set. A deploy migrates the"
  echo "database config.toml names ($DB). Unset it and run again. Nothing has changed."
  exit 1
fi
# The hub and alembic put the path into a SQLAlchemy URL, where '?' starts the
# query: they would migrate the path cut there, while the backup and the
# integrity check read it whole (#419 F1).
case "$DB" in
  *\?*)
    echo "STOP: the database path in config.toml has a '?' in it, which the hub and"
    echo "alembic read as the start of a URL query. Rename it. Nothing has changed."
    exit 1 ;;
esac
# Before anything moves: a missing tool found halfway through would leave the
# hub half deployed.
[ -n "$UV" ] || { echo "STOP: no uv on this host (not on PATH, nor in $TOOL_PLACES)"; exit 1; }
BUILD_FRONTEND=yes
[ "$MODE" = tag ] && [ "$NOVA_HUB_BUILD_FRONTEND" != 1 ] && BUILD_FRONTEND=no
if [ "$BUILD_FRONTEND" = yes ]; then
  [ -n "$PNPM" ] || { echo "STOP: no pnpm on this host (not on PATH, nor in $TOOL_PLACES)"; exit 1; }
else
  command -v curl > /dev/null || { echo "STOP: no curl on this host, to fetch the frontend"; exit 1; }
fi
# Beside the tree, so the swap into place is a rename on the same filesystem.
FRONTEND_STAGE=$(mktemp -d "$(dirname "$LIVE")/.nova-hub-frontend.XXXXXX")

if [ "$MODE" != here ]; then
  echo
  echo "=== guard: the working tree must be clean ==="
  # A dirty tree here means someone edited a pinned hub by hand. Checking out
  # over the top would destroy that silently, which is the one thing a deploy
  # script must never do.
  if [ -n "$(git status --porcelain)" ]; then
    echo "STOP: uncommitted changes in $LIVE"
    git status --short
    echo
    echo "Work out where these came from before deploying."
    exit 1
  fi
  echo "clean"

  echo
  echo "=== fetch ==="
  timeout 120 git fetch --tags origin

  if [ "$MODE" = tag ]; then
    if ! git rev-parse -q --verify "refs/tags/$TARGET" > /dev/null; then
      echo
      echo "STOP: no such tag '$TARGET'. Available:"
      git tag -l 'v*' | sort -V | tail -10
      exit 1
    fi
    TARGET_COMMIT=$(git rev-list -1 "$TARGET")
  else
    # A branch is taken as gitea has it, not as a stale local copy.
    TARGET_COMMIT=$(git rev-parse -q --verify "origin/$TARGET^{commit}" 2>/dev/null \
      || git rev-parse -q --verify "$TARGET^{commit}" 2>/dev/null) \
      || { echo "STOP: no branch or commit '$TARGET' on origin"; exit 1; }
  fi

  RESUMING=no
  if [ "$TARGET_COMMIT" = "$(git rev-parse HEAD)" ]; then
    if [ "$(cat "$DEPLOYED_FILE" 2>/dev/null)" = "$TARGET_COMMIT" ]; then
      echo
      echo "Already at $TARGET. Nothing to do."
      exit 0
    fi
    # Checked out, but no deploy of it finished: the venv, frontend,
    # migrations or validation may be missing. Do them again (#381).
    echo
    echo "At $TARGET, but no deploy of it finished: running its steps again."
    RESUMING=yes
  fi

  echo
  echo "=== what changes ==="
  git diff --stat HEAD "$TARGET_COMMIT" | tail -20
  echo
  echo "migrations this brings in:"
  NEW_MIGRATIONS=$(git diff --name-only --diff-filter=A HEAD "$TARGET_COMMIT" -- alembic/versions/ || true)
  if [ -z "$NEW_MIGRATIONS" ]; then
    echo "  (none)"
  else
    echo "$NEW_MIGRATIONS" | sed 's/^/  /'
  fi

  echo
  echo "=== the venv $TARGET needs (dry run, before anything moves) ==="
  # Judged against the target's lock, read without checking it out.
  PROBE=$(mktemp -d)
  git show "$TARGET_COMMIT:pyproject.toml" > "$PROBE/pyproject.toml"
  git show "$TARGET_COMMIT:uv.lock" > "$PROBE/uv.lock"
  # The Python the venv is built on (#314): without it the probe would pick
  # uv's newest and misjudge whether the real sync rebuilds the venv.
  if git cat-file -e "$TARGET_COMMIT:.python-version" 2>/dev/null; then
    git show "$TARGET_COMMIT:.python-version" > "$PROBE/.python-version"
  fi
  UV_PROJECT_ENVIRONMENT="$LIVE/.venv" "$UV" sync --frozen --no-dev --dry-run \
    --project "$PROBE" > "$PROBE/plan.txt" 2>&1 || { cat "$PROBE/plan.txt"; rm -rf "$PROBE"; exit 1; }
  grep -E '^ [-+~] ' "$PROBE/plan.txt" || echo "  (no change)"
  LOSSES=$(venv_losses < "$PROBE/plan.txt")
  # A venv uv would build afresh (another Python, or none there) lists every
  # package as new and none as lost, so it is caught here instead.
  if grep -qE '^Would (create|replace)' "$PROBE/plan.txt"; then
    LOSSES="$LOSSES
  rebuilds the venv: $(grep -E '^Would (create|replace)' "$PROBE/plan.txt")"
  fi
  rm -rf "$PROBE"
  if [ -n "$LOSSES" ] && [ "$NOVA_HUB_ALLOW_VENV_LOSSES" != 1 ]; then
    echo
    echo "STOP: the venv would lose or go back on these:"
    echo "$LOSSES"
    echo "Nothing has changed. If that is intended, run again with"
    echo "NOVA_HUB_ALLOW_VENV_LOSSES=1."
    exit 1
  fi
fi

if [ "$BUILD_FRONTEND" = no ]; then
  echo
  echo "=== the frontend CI built for $TARGET (before anything moves) ==="
  url="$FRONTEND_PACKAGES/$TARGET"
  for f in nova-hub-frontend.tgz nova-hub-frontend.tgz.sha256; do
    if ! curl -sSf --max-time 300 -o "$FRONTEND_STAGE/$f" "$url/$f"; then
      echo
      echo "STOP: no frontend build for $TARGET at $url/$f"
      echo "CI publishes one when the tag is pushed and its tests have passed (the"
      echo "release workflow's gate). A gate that closed means the tag failed its tests:"
      echo "tag a fixed version. For a tag pushed before the workflow, run it by hand"
      echo "with the tag. Or build it here,"
      echo "with the memory for it, by running again with NOVA_HUB_BUILD_FRONTEND=1."
      echo "Nothing has changed."
      exit 1
    fi
  done
  (cd "$FRONTEND_STAGE" && sha256sum -c nova-hub-frontend.tgz.sha256) \
    || { echo "STOP: the frontend build does not match its checksum. Nothing has changed."; exit 1; }
  tar -xzf "$FRONTEND_STAGE/nova-hub-frontend.tgz" -C "$FRONTEND_STAGE"
  BUILT_FROM=$(cat "$FRONTEND_STAGE/COMMIT" 2>/dev/null || true)
  if [ "$BUILT_FROM" != "$TARGET_COMMIT" ]; then
    echo "STOP: the frontend published for $TARGET was built from '$BUILT_FROM',"
    echo "not $TARGET_COMMIT. Nothing has changed."
    exit 1
  fi
  [ -f "$FRONTEND_STAGE/dist/index.html" ] \
    || { echo "STOP: the frontend build has no dist/index.html. Nothing has changed."; exit 1; }
  echo "built by CI from $(echo "$BUILT_FROM" | cut -c1-7), checksum ok"
fi

if [ "$MODE" = here ]; then
  echo
  echo "=== the venv this tree needs (dry run, before anything moves) ==="
  PLAN=$("$UV" sync --frozen --dry-run 2>&1) \
    || { echo "$PLAN"; echo "STOP: uv cannot plan the venv. Nothing in the venv has changed."; exit 1; }
  # A venv built afresh (another Python: .python-version, #314) keeps nothing
  # the lock lacks, --inexact or not, so the telemetry wrapper would go and
  # the unit crash-loop (#213). Stop before the swap, not after it.
  if echo "$PLAN" | grep -qE '^Would replace' && [ "$NOVA_HUB_ALLOW_VENV_LOSSES" != 1 ]; then
    echo "STOP: uv would build the venv afresh:"
    echo "$PLAN" | grep -E '^(Using|Would replace)'
    echo "Anything installed outside uv.lock (the telemetry wrapper on dev) would go."
    echo "Nothing has changed. Rebuild the venv the way the"
    echo "nova_hub ansible role does, or run again with NOVA_HUB_ALLOW_VENV_LOSSES=1."
    exit 1
  fi
  EXTRAS=$(echo "$PLAN" | venv_losses | grep '^  removes' || true)
  if [ -n "$EXTRAS" ]; then
    echo "kept, though not in uv.lock:"
    echo "$EXTRAS" | sed 's/^  removes */  /'
  fi
fi

echo
echo "=== database backup before anything moves ==="
# write_pending PHASE: record this attempt (see PENDING_FILE), atomically.
write_pending() {
  printf '%s\n%s\n%s\n%s\n' "$ROLLBACK_COMMIT" "$1" "$STAMP" "$DB" > "$PENDING_FILE.tmp"
  mv "$PENDING_FILE.tmp" "$PENDING_FILE"
}
PENDING_PHASE=
ROLLBACK_COMMIT=$(git rev-parse HEAD)
if [ -f "$PENDING_FILE" ]; then
  PENDING_ROLLBACK=$(sed -n 1p "$PENDING_FILE")
  PENDING_PHASE=$(sed -n 2p "$PENDING_FILE")
  PENDING_STAMP=$(sed -n 3p "$PENDING_FILE")
  PENDING_DB=$(sed -n 4p "$PENDING_FILE")
  echo "an earlier deploy didn't finish ($PENDING_PHASE)"
  ROLLBACK_COMMIT=$PENDING_ROLLBACK
  if [ "$PENDING_PHASE" = migrating ]; then
    if [ "$PENDING_DB" != "$DB" ]; then
      echo "STOP: it was migrating $PENDING_DB, and config.toml now names $DB."
      echo "Nothing has changed. Reconcile the two, then remove $PENDING_FILE"
      echo "to take a fresh backup."
      exit 1
    fi
    case "$PENDING_STAMP" in
      [0-9]*-[0-9]*) ;;
      *) PENDING_STAMP= ;;
    esac
    if [ -z "$PENDING_STAMP" ] || [ ! -f "$DATA/nova-hub.db.bak-deploy-$PENDING_STAMP" ]; then
      echo "STOP: its backup from before migrating (nova-hub.db.bak-deploy-$PENDING_STAMP) is gone."
      echo "Nothing has changed. Remove $PENDING_FILE to go on with a backup"
      echo "of the database as it is now, which may be part-migrated."
      exit 1
    fi
  fi
elif [ "$MODE" != here ] && [ "$RESUMING" = yes ]; then
  # HEAD is the target already, from a deploy that stopped before pending
  # records existed: the commit to go back to is the one it recorded.
  ROLLBACK_COMMIT=$(cat "$ROLLBACK_FILE" 2>/dev/null || git rev-parse HEAD)
fi
if [ "$PENDING_PHASE" = migrating ]; then
  STAMP=$PENDING_STAMP
  echo "keeping its backup, from before it migrated:"
else
  db_backup "$DB" "$DATA/nova-hub.db.bak-deploy-$STAMP"
fi
ls -la "$DATA/nova-hub.db.bak-deploy-$STAMP"
if [ "$MODE" != here ]; then
  printf '%s\n' "$ROLLBACK_COMMIT" > "$ROLLBACK_FILE.tmp"
  mv "$ROLLBACK_FILE.tmp" "$ROLLBACK_FILE"
  echo "rollback commit: $(echo "$ROLLBACK_COMMIT" | cut -c1-7)"
fi

echo
echo "=== prune old deploy backups (keeping $KEEP_BACKUPS) ==="
# Every deploy leaves a copy of the database behind. Without this the pile
# grows with no ceiling. Only backups this script made are eligible: the
# bak-deploy- prefix is the whole policy, so a backup an operator took by hand
# under any other name is never touched.
# The backup this deploy will name for a rollback is kept whatever its age.
ls -1t "$DATA"/nova-hub.db.bak-deploy-* 2>/dev/null \
  | grep -vxF "$DATA/nova-hub.db.bak-deploy-$STAMP" \
  | tail -n +"$KEEP_BACKUPS" | while read -r old_backup; do
  echo "removing $(basename "$old_backup") ($(du -h "$old_backup" | cut -f1))"
  rm -f "$old_backup"
done
KEPT=$(ls -1t "$DATA"/nova-hub.db.bak-deploy-* 2>/dev/null | sed 's|.*/|  |')
echo "kept:"
[ -n "$KEPT" ] && echo "$KEPT" || echo "  (none)"

# From here the live hub changes: no earlier deploy is finished any more, even
# one of this same commit, and this one is pending until it finishes (#381).
rm -f "$DEPLOYED_FILE"
if [ "$PENDING_PHASE" = migrating ]; then
  write_pending migrating
else
  write_pending prepared
fi

if [ "$MODE" != here ]; then
  echo
  echo "=== check out $TARGET ==="
  # Detached on purpose. config.toml and frontend/dist are gitignored, so neither
  # is touched by this. Never run `git clean -fdx` here: it would take
  # config.toml, frontend/dist and node_modules with it.
  git checkout --quiet --detach "$TARGET_COMMIT"
  git log --oneline -1
  git status --short
  echo "(no output above = clean)"
fi

echo
echo "=== sync the venv from uv.lock ==="
# A pinned hub gets exactly the lock, without the test tools: what CI and the
# rig run, and the guard above has already said what that removes.
#
# Dev gets the lock's versions plus its test tools, but nothing is removed:
# novahub-hl's unit runs the DataTruss wrapper (nova_hub_telemetry), which the
# nova_hub ansible role installs outside the lock. An exact sync took it out
# and the next restart crash-looped (#215). What an exact sync would have
# removed is listed, so a stale package is still seen.
if [ "$MODE" = here ]; then
  step "$UV" sync --frozen --inexact
else
  step "$UV" sync --frozen --no-dev
fi

echo
echo "=== the frontend ==="
# dist is not in git and is what the browser actually loads, so a checkout alone
# leaves the UI on the previous version. The new one is made complete in the
# stage first: a build that fails leaves the old dist serving.
cd "$LIVE/frontend"
if [ "$BUILD_FRONTEND" = yes ]; then
  # CI=true: pnpm never stops to ask. The arguments go to vite build, the last
  # command in the build script.
  step env CI=true "$PNPM" install --frozen-lockfile --prefer-offline
  step "$PNPM" run build --outDir "$FRONTEND_STAGE/dist" --emptyOutDir
else
  echo "(the build CI published for $TARGET)"
fi
rm -rf "$FRONTEND_STAGE/dist.old"
[ -d dist ] && mv dist "$FRONTEND_STAGE/dist.old"
mv "$FRONTEND_STAGE/dist" dist
echo "--- dist: ---"
ls dist
cd "$LIVE"

echo
echo "=== apply migrations ==="
.venv/bin/alembic current 2>&1 | tail -1
write_pending migrating
step .venv/bin/alembic upgrade head
echo "now at:"
.venv/bin/alembic current 2>&1 | tail -1
# A check that can't run, or that finds a fault, stops the deploy before
# anything validates or reports it done (#396).
# Not "deploy the previous tag": that would migrate and check the damaged
# database again. Keep what is there, and restore only a backup that checks.
integrity_stop() {
  echo "STOP: $1"
  echo "The migrations have run. Stop the hub, and keep the database as it is,"
  echo "with its -wal and -shm files, before anything else."
  echo "Check the backup from before migrating before you restore it:"
  echo "  $DATA/nova-hub.db.bak-deploy-$STAMP"
  echo "To roll back: restore that backup once it checks ok, bring across anything"
  echo "written since, then deploy the previous version."
  exit 1
}
INTEGRITY=$(db_integrity "$DB") || integrity_stop "the database integrity check could not run on $DB."
echo "integrity: $INTEGRITY"
[ "$INTEGRITY" = ok ] || integrity_stop "the database integrity check reported a fault (above)."

echo
echo "=== the new tree loads ==="
.venv/bin/python -c "
import main
from backend.core.version import version_info
print('app version:', main.app.version)
print('build:', version_info())
"

if [ "$MODE" != here ]; then
  echo
  echo "=== tree still clean after building? ==="
  git status --short
  echo "(no output above = clean)"
fi

echo
echo "=== validate ==="
# step, not a pipe into tail: tail's status would hide a failed validation (#382).
step .venv/bin/python run.py --validate

if [ "$MODE" = here ]; then
  echo
  if systemctl --user cat nova-hub.service > /dev/null 2>&1; then
    echo "=== restart (user unit) ==="
    systemctl --user restart nova-hub
    sleep 3
    systemctl --user is-active nova-hub
  else
    echo "No user unit for nova-hub here: restart the hub yourself."
  fi
  rm -f "$PENDING_FILE"
  exit 0
fi

# Only now is this commit deployed; a rerun of the same target that stopped
# anywhere above does every step again (#381). Temp file and rename, so a
# half-written record can't name a commit.
printf '%s\n' "$TARGET_COMMIT" > "$DEPLOYED_FILE.tmp"
mv "$DEPLOYED_FILE.tmp" "$DEPLOYED_FILE"
rm -f "$PENDING_FILE"

echo
echo "======================================================================"
echo " Deployed $TARGET. The service has NOT been restarted."
echo ""
echo "   sudo systemctl restart nova-hub"
echo ""
echo " Then check its log (the script, never an inline grep over ssh: #283):"
echo ""
echo "   $LIVE/deploy/check-logs.sh --since \"<the restart's time>\""
echo ""
echo " and hard-reload the browser (Ctrl-Shift-R): index.html is not"
echo " content-hashed, so a cached copy keeps asking for the old bundle."
echo ""
echo " To go back with no schema change: ~/deploy.sh <previous tag>."
echo " The commit it replaced is in $ROLLBACK_FILE."
echo " If this deploy migrated and that is what went wrong, the previous tag"
echo " can't read the new schema: stop the hub first, and keep the database"
echo " with its -wal and -shm files. Check the backup from before migrating,"
echo " restore $DATA/nova-hub.db.bak-deploy-$STAMP once it checks ok,"
echo " bring across anything written since, then deploy the previous tag (#415)."
echo "======================================================================"
