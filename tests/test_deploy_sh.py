"""deploy/deploy.sh: the repo's pinned Python (.python-version, #314), and a
deploy that stops partway (#381, #382).

Each test runs the real script against a scratch hub tree, with a fake `uv`
first on PATH that prints a canned `--dry-run` plan and records what it was
asked to do. The tree's .venv/bin holds stand-ins for the app (`import main`,
`run.py --validate`: $FAKE_VALIDATE=bad fails it) and alembic; anything else
goes to the real Python.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "deploy" / "deploy.sh"

FAKE_UV = """#!/bin/sh
# Records each call; a dry run prints $FAKE_PLAN, and notes the pin the
# --project folder carries (or none).
log={log}
case " $* " in
  *" --dry-run "*)
    project=
    prev=
    for a in "$@"; do [ "$prev" = --project ] && project=$a; prev=$a; done
    if [ -n "$project" ]; then
      if [ -f "$project/.python-version" ]; then
        echo "probe pin $(cat "$project/.python-version")" >> "$log"
      else
        echo "probe pin none" >> "$log"
      fi
    fi
    printf "%b" "$FAKE_PLAN"
    exit 0 ;;
esac
echo "uv $*" >> "$log"
"""

FAKE_PYTHON = """#!/bin/sh
case "$1" in
  -c) case "$2" in
        *"import main"*) echo "app version: test"; exit 0 ;;
        # $FAKE_INTEGRITY: what pragma integrity_check says, or "crash"
        *"integrity_check"*) if [ -n "$FAKE_INTEGRITY" ]; then
            [ "$FAKE_INTEGRITY" = crash ] && {{ echo "Traceback: boom" >&2; exit 1; }}
            echo "$FAKE_INTEGRITY"; exit 0
          fi ;;
      esac ;;
  run.py) echo "validate: ${{FAKE_VALIDATE:-ok}}"; [ "${{FAKE_VALIDATE:-ok}}" = ok ]; exit $? ;;
esac
exec {python} "$@"
"""

# With $FAKE_PNPM=ok, a build puts an index.html where --outDir says.
FAKE_PNPM = """#!/bin/sh
[ "$FAKE_PNPM" = ok ] || { echo 'no pnpm in this test' >&2; exit 1; }
out=
prev=
for a in "$@"; do [ "$prev" = --outDir ] && out=$a; prev=$a; done
[ -n "$out" ] && mkdir -p "$out" && echo built > "$out/index.html"
exit 0
"""

REBUILD = "Using CPython 3.14.10\\nWould replace project environment at: .venv\\nWould install 1 package\\n + fastapi==1.0\\n"
IN_PLACE = "Would install 1 package\\n + fastapi==1.0\\n"


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def hub(tmp_path):
    """A hub tree (a git checkout with its origin), a data folder, and a run()
    that calls deploy.sh there with the fake uv (and a pnpm that fails, as
    --here wants one on PATH)."""
    live, data, home, bin_dir = (tmp_path / n for n in ("nova-hub", "nova-data", "home", "bin"))
    for d in (live, data, home, bin_dir):
        d.mkdir()
    log = tmp_path / "uv.log"
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV.format(log=log))
    uv.chmod(0o755)
    pnpm = bin_dir / "pnpm"
    pnpm.write_text(FAKE_PNPM)
    pnpm.chmod(0o755)

    venv_bin = live / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").write_text(FAKE_PYTHON.format(python=sys.executable))
    (venv_bin / "alembic").write_text("#!/bin/sh\necho \"alembic $*\"\n")
    for f in ("python", "alembic"):
        (venv_bin / f).chmod(0o755)
    (live / "config.toml").write_text(f'[database]\npath = "{data / "nova-hub.db"}"\n')
    (live / ".gitignore").write_text(".venv/\nconfig.toml\nfrontend/dist/\nfrontend/node_modules/\n")
    (live / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n')
    (live / "uv.lock").write_text("version = 1\n")
    (live / "frontend").mkdir()
    (live / "frontend" / "package.json").write_text("{}\n")
    _git(live, "init", "-q", "-b", "main")
    _git(live, "add", ".gitignore", "pyproject.toml", "uv.lock", "frontend/package.json")
    _git(live, "commit", "-q", "-m", "base")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(live), str(origin))
    _git(live, "remote", "add", "origin", str(origin))

    def run(*args, **env):
        base = {k: v for k, v in os.environ.items()
                if k not in ("NOVA_HUB_ALLOW_VENV_LOSSES", "NOVA_HUB_DB_URL")}
        full = {**base, "HOME": str(home), "NOVA_HUB_DIR": str(live),
                "NOVA_HUB_DATA": str(data),
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **env}
        # A pinned deploy refuses to run from inside the tree: run a copy.
        copy = home / "deploy.sh"
        copy.write_text(SCRIPT.read_text())
        result = subprocess.run(["sh", str(copy), *args], capture_output=True, text=True,
                                timeout=60, env=full, cwd=live)
        return result, log.read_text().splitlines() if log.exists() else []

    run.live, run.origin, run.home = live, origin, home
    return run


def _push_branch_with_pin(hub, pin):
    """A branch on origin whose tree pins `pin` (or carries no pin)."""
    work = hub.live.parent / "work"
    _git(hub.live.parent, "clone", "-q", str(hub.origin), str(work))
    _git(work, "checkout", "-q", "-b", "next")
    if pin:
        (work / ".python-version").write_text(pin + "\n")
        _git(work, "add", ".python-version")
    _git(work, "commit", "-q", "--allow-empty", "-m", "next")
    _git(work, "push", "-q", "origin", "next")


def test_the_dry_run_reads_the_targets_python_pin(hub):
    """Without the pin the probe judged the venv on uv's newest Python."""
    _push_branch_with_pin(hub, "3.14")
    result, calls = hub("--ref", "next", FAKE_PLAN=REBUILD)
    assert "probe pin 3.14" in calls, (calls, result.stdout, result.stderr)
    assert result.returncode == 1
    assert "rebuilds the venv: Would replace" in result.stdout
    assert not any(c.startswith("uv sync") for c in calls), calls


def test_a_target_with_no_pin_is_probed_without_one(hub):
    _push_branch_with_pin(hub, None)
    result, calls = hub("--ref", "next", FAKE_PLAN=IN_PLACE)
    assert "probe pin none" in calls, (calls, result.stdout, result.stderr)


def test_here_stops_before_a_venv_rebuild(hub):
    """The rebuild would drop what the lock lacks: dev's telemetry wrapper (#213).
    It stops before the backup, so a refusal repeated by dev-sync's timer
    can't rotate the earlier deploys' backups away (F2 on PR #380)."""
    data = hub.live.parent / "nova-data"
    seeded = {f"nova-hub.db.bak-deploy-2026122{n}-000000": f"backup {n}" for n in range(3)}
    for name, text in seeded.items():
        (data / name).write_text(text)
    result, calls = hub("--here", FAKE_PLAN=REBUILD)
    assert {p.name: p.read_text() for p in data.glob("nova-hub.db.bak-deploy-*")} == seeded
    assert result.returncode == 1, result.stdout
    assert "STOP: uv would build the venv afresh" in result.stdout
    assert "Using CPython 3.14.10" in result.stdout
    assert not any(c.startswith("uv sync") for c in calls), calls


def test_here_rebuilds_the_venv_when_told_to(hub):
    result, calls = hub("--here", FAKE_PLAN=REBUILD, NOVA_HUB_ALLOW_VENV_LOSSES="1")
    assert "uv sync --frozen --inexact" in calls, (calls, result.stdout)
    # It goes on past the venv, to the frontend (which this tree lacks).
    assert "=== the frontend ===" in result.stdout


def test_here_syncs_in_place_as_before(hub):
    result, calls = hub("--here", FAKE_PLAN=IN_PLACE)
    assert "uv sync --frozen --inexact" in calls, (calls, result.stdout)
    assert "afresh" not in result.stdout


def test_here_stops_when_uv_cannot_plan(hub, tmp_path):
    failing = tmp_path / "bin" / "uv"
    failing.write_text("#!/bin/sh\necho 'error: no interpreter for 3.14' >&2\nexit 2\n")
    result, _ = hub("--here")
    assert result.returncode == 1
    assert "no interpreter for 3.14" in result.stdout
    assert "STOP: uv cannot plan the venv" in result.stdout


# ── a deploy that stops partway (#381, #382) ─────────────────────────────

def _deploy(hub, **env):
    return hub("--ref", "next", **{"FAKE_PLAN": IN_PLACE, "FAKE_PNPM": "ok", **env})


def test_a_failed_validation_stops_the_deploy(hub):
    """#382: run.py --validate was piped into tail, whose status hid a failure."""
    _push_branch_with_pin(hub, "3.14")
    result, _ = _deploy(hub, FAKE_VALIDATE="bad")
    assert result.returncode == 1, result.stdout
    assert "validate: bad" in result.stdout
    assert "STOP: this step failed: .venv/bin/python run.py --validate" in result.stdout
    assert "Deployed next" not in result.stdout
    assert not (hub.home / "deploy-deployed-commit.txt").exists()


def test_a_deploy_that_stopped_partway_runs_again_at_the_same_commit(hub):
    """#381: the checkout comes first, so HEAD at the target used to read as
    done and the rerun did nothing."""
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=hub.live, capture_output=True,
                          text=True, check=True).stdout.strip()
    _push_branch_with_pin(hub, "3.14")
    _deploy(hub, FAKE_VALIDATE="bad")

    result, calls = _deploy(hub)
    assert result.returncode == 0, result.stdout
    assert "no deploy of it finished: running its steps again" in result.stdout
    assert "Deployed next" in result.stdout
    target = subprocess.run(["git", "rev-parse", "HEAD"], cwd=hub.live, capture_output=True,
                            text=True, check=True).stdout.strip()
    assert (hub.home / "deploy-deployed-commit.txt").read_text().strip() == target
    # The rollback still names the commit before the first attempt, not the target.
    assert (hub.home / "deploy-rollback-commit.txt").read_text().strip() == base

    result, _ = _deploy(hub)
    assert result.returncode == 0
    assert "Already at next. Nothing to do." in result.stdout


def test_a_failed_rollback_to_a_deployed_commit_is_not_taken_as_done(hub):
    """F1 on #387: next deployed, main failed, the way back to next failed
    after its checkout: the old record of next must not make the next try a
    no-op."""
    _push_branch_with_pin(hub, "3.14")
    assert _deploy(hub)[0].returncode == 0
    assert hub("--ref", "main", FAKE_PLAN=IN_PLACE, FAKE_PNPM="ok",
               FAKE_VALIDATE="bad")[0].returncode == 1
    assert _deploy(hub, FAKE_PNPM="bad")[0].returncode == 1
    assert not (hub.home / "deploy-deployed-commit.txt").exists()

    result, _ = _deploy(hub)
    assert "Nothing to do" not in result.stdout
    assert "Deployed next" in result.stdout


def test_retries_keep_the_backup_from_before_the_first_attempt(hub, tmp_path):
    """F2 on #387: a retry's own backup would be of a database the failed
    attempt may have migrated, and enough retries pruned the first one."""
    data = tmp_path / "nova-data"
    stamps = []
    _push_branch_with_pin(hub, "3.14")
    for _ in range(4):
        result, _ = _deploy(hub, FAKE_VALIDATE="bad")
        assert result.returncode == 1
        stamps.append(sorted(p.name for p in data.glob("nova-hub.db.bak-deploy-*")))
    assert all(s == stamps[0] for s in stamps) and len(stamps[0]) == 1
    first = stamps[0][0]
    assert "keeping its backup" in result.stdout

    result, _ = _deploy(hub)
    assert result.returncode == 0
    assert f"restore {data / first}" in result.stdout
    assert not (data / ".nova-hub-deploy-pending").exists()
    # The next deploy takes a backup of its own.
    _git(hub.live, "fetch", "-q", "origin")
    result, _ = hub("--ref", "main", FAKE_PLAN=IN_PLACE, FAKE_PNPM="ok")
    assert result.returncode == 0, result.stdout
    assert "keeping its backup" not in result.stdout


def _rows(db):
    import sqlite3
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
        return [r[0] for r in con.execute("SELECT v FROM t ORDER BY v")]
    finally:
        con.close()


def _write(db, value):
    import sqlite3
    con = sqlite3.connect(db)
    with con:
        con.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
        con.execute("INSERT INTO t VALUES (?)", (value,))
    con.close()


def test_a_retry_before_migrations_backs_up_the_database_as_it_is_now(hub, tmp_path):
    """F4 on #387: the first attempt failed before touching the database and
    the hub kept taking writes; the retry's backup must hold them."""
    data = tmp_path / "nova-data"
    _write(data / "nova-hub.db", "before")
    _push_branch_with_pin(hub, "3.14")
    assert _deploy(hub, FAKE_PNPM="bad")[0].returncode == 1
    _write(data / "nova-hub.db", "between")
    import time
    time.sleep(1.1)  # a new stamp

    result, _ = _deploy(hub)
    assert result.returncode == 0, result.stdout
    backup = result.stdout.split("restore ", 1)[1].split()[0]
    assert _rows(backup) == ["before", "between"]


def test_a_retry_after_migrations_against_another_database_stops(hub, tmp_path):
    """F5 on #387: the kept backup is of the database the first attempt
    migrated, not of the one config.toml names now."""
    data = tmp_path / "nova-data"
    _push_branch_with_pin(hub, "3.14")
    assert _deploy(hub, FAKE_VALIDATE="bad")[0].returncode == 1
    (hub.live / "config.toml").write_text(f'[database]\npath = "{data / "other.db"}"\n')

    result, calls = _deploy(hub)
    assert result.returncode == 1
    assert "STOP: it was migrating" in result.stdout
    assert "Nothing has changed" in result.stdout
    assert "Deployed" not in result.stdout


def test_a_finished_record_wins_over_a_pending_one_left_behind(hub, tmp_path):
    """F6 on #387: stopped between writing the finished record and removing
    the pending one, the deploy did finish; the next one starts afresh."""
    data = tmp_path / "nova-data"
    _push_branch_with_pin(hub, "3.14")
    assert _deploy(hub, FAKE_VALIDATE="bad")[0].returncode == 1
    stale = (data / ".nova-hub-deploy-pending").read_text()
    assert _deploy(hub)[0].returncode == 0
    (data / ".nova-hub-deploy-pending").write_text(stale)
    deployed = (hub.home / "deploy-deployed-commit.txt").read_text().strip()

    _git(hub.live, "fetch", "-q", "origin")
    result, _ = hub("--ref", "main", FAKE_PLAN=IN_PLACE, FAKE_PNPM="ok")
    assert result.returncode == 0, result.stdout
    assert "didn't finish" not in result.stdout
    assert (hub.home / "deploy-rollback-commit.txt").read_text().strip() == deployed


def test_a_second_deploy_stops_while_one_is_running(hub, tmp_path):
    """F7 on #387: the records assume one deploy at a time."""
    import fcntl
    _push_branch_with_pin(hub, "3.14")
    data = tmp_path / "nova-data"
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=hub.live,
                          capture_output=True, text=True).stdout
    with open(hub.home / ".nova-hub-deploy.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the running deploy
        result, _ = _deploy(hub)
        assert result.returncode == 1
        assert "STOP: another nova-hub deploy is running" in result.stdout
        assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=hub.live,
                              capture_output=True, text=True).stdout == head
        assert not (data / ".nova-hub-deploy-pending").exists()
        assert not list(data.glob("nova-hub.db.bak-deploy-*"))
    assert _deploy(hub)[0].returncode == 0


# ── a venv with no interpreter (#390) ────────────────────────────────────

def _no_python_path(tmp_path):
    """A folder of the tools deploy.sh uses, with no Python among them."""
    bare = tmp_path / "bare"
    bare.mkdir(exist_ok=True)
    for tool in ("git", "sh", "flock", "date", "mktemp", "readlink", "cat", "grep", "sed",
                 "awk", "ls", "rm", "mv", "cut", "tail", "head", "dirname", "basename",
                 "tr", "wc", "du", "find", "printf", "sort", "mkdir", "timeout"):
        found = subprocess.run(["sh", "-c", f"command -v {tool}"], capture_output=True,
                               text=True).stdout.strip()
        if found.startswith("/") and not (bare / tool).exists():
            (bare / tool).symlink_to(found)
    return str(bare)


def test_a_venv_with_no_interpreter_can_still_be_rebuilt(hub, tmp_path):
    """#390: config.toml and the backup were read with .venv/bin/python, so a
    rebuild cut short after uv removed it stopped every retry before uv."""
    _push_branch_with_pin(hub, "3.14")
    (hub.live / ".venv" / "bin" / "python").unlink()
    # The host's python3 is this one, whatever else is on PATH (#395 F2).
    (tmp_path / "bin" / "python3").symlink_to(sys.executable)
    result, calls = hub("--ref", "next", FAKE_PLAN=REBUILD, FAKE_PNPM="ok",
                        NOVA_HUB_ALLOW_VENV_LOSSES="1")
    assert "the venv has no working Python" in result.stdout, result.stdout
    assert list((tmp_path / "nova-data").glob("nova-hub.db.bak-deploy-*"))
    assert any(c.startswith("uv sync") for c in calls), calls


def test_with_no_python_at_all_it_stops_before_anything_moves(hub, tmp_path):
    _push_branch_with_pin(hub, "3.14")
    (hub.live / ".venv" / "bin" / "python").unlink()
    result, calls = hub("--ref", "next", FAKE_PLAN=IN_PLACE,
                        PATH=f"{tmp_path / 'bin'}:{_no_python_path(tmp_path)}")
    assert result.returncode == 1
    assert "STOP: no Python with tomllib and sqlite3" in result.stdout, result.stdout
    assert not any(c.startswith("uv sync") for c in calls)


def test_the_status_view_needs_no_python(hub, tmp_path):
    """#395 F1: with no Python at all, deploy.sh with no arguments still shows
    where the hub is."""
    (hub.live / ".venv" / "bin" / "python").unlink()
    result, _ = hub(PATH=f"{tmp_path / 'bin'}:{_no_python_path(tmp_path)}")
    assert result.returncode == 0, result.stdout
    assert "Usage: deploy.sh" in result.stdout


@pytest.mark.parametrize("says", ["*** in database main ***\nPage 7: btreeInitPage() returns error code 11",
                                  "crash"])
def test_a_database_that_fails_its_integrity_check_stops_the_deploy(hub, says):
    """#396: the check's result was only echoed, so a fault or a crash passed."""
    _push_branch_with_pin(hub, "3.14")
    result, _ = _deploy(hub, FAKE_INTEGRITY=says)
    assert result.returncode == 1, result.stdout
    assert "STOP: the database integrity check" in result.stdout
    assert "Check the backup from before migrating" in result.stdout
    assert "deploy.sh <previous tag>" not in result.stdout
    assert "validate:" not in result.stdout
    assert not (hub.home / "deploy-deployed-commit.txt").exists()


def test_a_healthy_database_still_deploys(hub):
    _push_branch_with_pin(hub, "3.14")
    result, _ = _deploy(hub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "integrity: ok" in result.stdout


def test_a_database_url_override_stops_the_deploy_before_anything_moves(hub):
    """#392: alembic would migrate the override while this backs up config.toml's."""
    _push_branch_with_pin(hub, "3.14")
    url = "postgresql://hub:s3cret-pass@db.example/hub"
    result, log = _deploy(hub, NOVA_HUB_DB_URL=url)
    assert result.returncode == 1, result.stdout
    assert "STOP: NOVA_HUB_DB_URL is set" in result.stdout
    assert "s3cret-pass" not in result.stdout + result.stderr
    assert "database backup" not in result.stdout
    assert not any(line.startswith("uv sync") for line in log)


def test_the_integrity_check_reads_a_database_whose_name_has_uri_characters(hub, tmp_path):
    """#414: a literal '#' ended the file URI's path, so the check could open
    another database (here: none, which sqlite makes empty and calls ok)."""
    import sqlite3
    odd = tmp_path / "hub#2.db"
    con = sqlite3.connect(odd)
    con.execute("create table t (x)")
    con.commit()
    con.close()
    (hub.live / "config.toml").write_text(f'[database]\npath = "{odd}"\n')
    _push_branch_with_pin(hub, "3.14")
    result, _ = _deploy(hub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "integrity: ok" in result.stdout
    assert not (tmp_path / "hub").exists(), "the check opened the path cut at '#'"


def test_a_database_path_with_a_question_mark_is_refused_before_anything_moves(hub, tmp_path):
    """#419 F1: alembic reads '?' as a URL query and would migrate the path cut
    there, while the backup and the integrity check read it whole."""
    odd = tmp_path / "hub?2.db"
    (hub.live / "config.toml").write_text(f'[database]\npath = "{odd}"\n')
    _push_branch_with_pin(hub, "3.14")
    result, log = _deploy(hub)
    assert result.returncode != 0
    assert "has a '?' in it" in result.stdout
    assert "Nothing has changed" in result.stdout
    assert "database backup" not in result.stdout
    assert not any(line.startswith("uv sync") for line in log)
    assert not list(tmp_path.glob("hub*"))


def test_the_success_banner_says_how_to_roll_back_a_migration(hub):
    """#415: it said to deploy the previous tag first, which can't read the
    new schema."""
    _push_branch_with_pin(hub, "3.14")
    result, _ = _deploy(hub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "can't read the new schema: stop the hub first" in result.stdout
    assert "then deploy the previous tag" in result.stdout
