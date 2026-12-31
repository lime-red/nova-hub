"""deploy/deploy.sh and the repo's pinned Python (.python-version, #314).

Each test runs the real script against a scratch hub tree, with a fake `uv`
first on PATH that prints a canned `--dry-run` plan and records what it was
asked to do.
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
    pnpm.write_text("#!/bin/sh\necho 'no pnpm in this test' >&2\nexit 1\n")
    pnpm.chmod(0o755)

    (live / ".venv" / "bin").mkdir(parents=True)
    (live / ".venv" / "bin" / "python").symlink_to(sys.executable)
    (live / "config.toml").write_text(f'[database]\npath = "{data / "nova-hub.db"}"\n')
    (live / ".gitignore").write_text(".venv/\nconfig.toml\n")
    (live / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n')
    (live / "uv.lock").write_text("version = 1\n")
    _git(live, "init", "-q", "-b", "main")
    _git(live, "add", ".gitignore", "pyproject.toml", "uv.lock")
    _git(live, "commit", "-q", "-m", "base")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(live), str(origin))
    _git(live, "remote", "add", "origin", str(origin))

    def run(*args, **env):
        base = {k: v for k, v in os.environ.items() if k != "NOVA_HUB_ALLOW_VENV_LOSSES"}
        full = {**base, "HOME": str(home), "NOVA_HUB_DIR": str(live),
                "NOVA_HUB_DATA": str(data),
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **env}
        # A pinned deploy refuses to run from inside the tree: run a copy.
        copy = home / "deploy.sh"
        copy.write_text(SCRIPT.read_text())
        result = subprocess.run(["sh", str(copy), *args], capture_output=True, text=True,
                                timeout=60, env=full, cwd=live)
        return result, log.read_text().splitlines() if log.exists() else []

    run.live, run.origin = live, origin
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
