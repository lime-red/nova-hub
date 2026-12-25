"""nightly.sh's dispatch inputs and kept transcripts (#282).

nightly.sh is the one command the rig's runner may sudo, and a dispatch's
inputs are typed by hand, so every value is checked before it goes anywhere.
Here a copy of nightly.sh runs against a fake run.sh that records its
arguments, with git stubbed, so nothing touches the network or the rig.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

LIVE = Path(__file__).resolve().parent / "live"
LIB = LIVE / "nightly_lib.sh"
SHA = "abc1234"


def _check(func: str, value: str) -> bool:
    result = subprocess.run(["bash", "-c", f'source "{LIB}"; {func} "$1"', "_", value],
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0


HOSTILE = [
    "",                       # empty
    "-k",                     # a leading dash: read as an option
    "--build",
    "ib'; id; '",             # quotes
    'ib" or "x',
    "ib; id",                 # ;
    "$(id)",                  # command substitution
    "`id`",
    "ib && id",
    "ib | id",
    "ib > /tmp/x",
    "a\nb",                   # a newline
    "x" * 201,                # too long
]


@pytest.mark.parametrize("value", [
    "test_ib_league_reset",
    "ib and not trunk",       # spaces: one argument, as the test below shows
    "(bre or fe) and not slow",
    "test_boards_join[release-v0.3.1]",
])
def test_select_takes_a_pytest_k_expression(value):
    assert _check("nightly_valid_select", value)


@pytest.mark.parametrize("value", HOSTILE)
def test_select_refuses_anything_else(value):
    assert not _check("nightly_valid_select", value)


@pytest.mark.parametrize("value", ["main", "feat/282-rig-inputs", "v0.8.1", "0123abc",
                                   "a" * 40, "release_0.9"])
def test_client_takes_a_ref_name_or_sha(value):
    assert _check("nightly_valid_ref", value)


@pytest.mark.parametrize("value", HOSTILE + [
    "main branch",            # a space
    "../etc", "a..b", "a//b", "feat/", "a.", "x.lock", "a/.b", "HEAD@{1}",
    "x" * 101,
])
def test_client_refuses_anything_else(value):
    assert not _check("nightly_valid_ref", value)


@pytest.mark.parametrize("value, ok", [("1", True), ("4256", True), ("0", False),
                                       ("12a", False), ("-1", False), ("", False),
                                       ("1 2", False), ("12345678901", False)])
def test_run_is_a_run_number(value, ok):
    assert _check("nightly_valid_run", value) is ok


# -- nightly.sh end to end, against a fake run.sh ----------------------------------

@pytest.fixture
def nightly(tmp_path):
    """A copy of tests/live with a run.sh that writes its arguments, one per
    line, to args and exits $FAKE_RC; git is stubbed on PATH."""
    live = tmp_path / "repo" / "tests" / "live"
    live.mkdir(parents=True)
    for name in ("nightly.sh", "nightly_lib.sh", "rig_lock.sh"):
        shutil.copy(LIVE / name, live / name)
    args = tmp_path / "args"
    logs = tmp_path / "logs"
    logs.mkdir()
    (live / "run.sh").write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$@" > {args}\n'
        f'[ -z "$FAKE_TRANSCRIPT" ] || echo transcript > "{logs}/$FAKE_TRANSCRIPT"\n'
        'exit "${FAKE_RC:-0}"\n')
    (live / "run.sh").chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "git").chmod(0o755)

    def run(*argv, **env):
        full_env = {**os.environ, "NOVATEST_RIG_LOCKED": "1", "NOVATEST_LOGS": str(logs),
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **env}
        result = subprocess.run(["bash", str(live / "nightly.sh"), *argv], capture_output=True,
                                text=True, env=full_env, timeout=30)
        recorded = args.read_text().splitlines() if args.exists() else None
        return result, recorded

    return run, logs


@pytest.mark.parametrize("option", ["--select", "--client", "--run"])
@pytest.mark.parametrize("value", ["ib'; id; '", "ib; id", "$(id)", "-k", "--build", "a b; c"])
def test_nightly_refuses_a_hostile_value_before_running_anything(nightly, option, value):
    run, _ = nightly
    result, recorded = run("my-branch", SHA, "games", option, value)
    assert result.returncode == 2, result.stderr
    assert f"refusing {option}" in result.stderr
    assert recorded is None


@pytest.mark.parametrize("argv, message", [
    (("my-branch", SHA, "games", "--select"), "--select needs a value"),
    (("my-branch", SHA, "games", "-k", "ib"), "not a part or option: -k"),
    (("my-branch", SHA, "--select", "ib", "games"), "usage"),   # the part comes first
    (("my-branch", SHA, "games", "games"), "usage"),
])
def test_nightly_refuses_a_malformed_command_line(nightly, argv, message):
    run, _ = nightly
    result, recorded = run(*argv)
    assert result.returncode == 2
    assert message in result.stderr
    assert recorded is None


def test_nightly_passes_select_and_client_on_as_single_words(nightly):
    run, _ = nightly
    result, recorded = run("my-branch", SHA, "games", "--select", "ib and not trunk",
                           "--client", "feat/x", "--run", "42")
    assert result.returncode == 0, result.stderr
    assert recorded[:5] == ["--setup", "--try", SHA, "--part", "games"]
    assert recorded[5:7] == ["--client", "feat/x"]
    assert recorded[-2:] == ["-k", "ib and not trunk"]


def test_nightly_without_options_passes_neither(nightly):
    run, _ = nightly
    result, recorded = run("my-branch", SHA, "ib-release")
    assert result.returncode == 0, result.stderr
    assert "-k" not in recorded and "--client" not in recorded


def test_a_part_with_no_selected_scenario_passes(nightly):
    """pytest exits 5 when -k picks nothing: with --select, that is a part the
    chosen scenarios are not in, and its job should not fail."""
    run, _ = nightly
    result, _ = run("my-branch", SHA, "games", "--select", "ib_league", FAKE_RC="5")
    assert result.returncode == 0
    assert "nothing to play here" in result.stderr


def test_no_tests_without_select_still_fails(nightly):
    run, _ = nightly
    result, _ = run("my-branch", SHA, "games", FAKE_RC="5")
    assert result.returncode == 5


def test_a_failed_run_keeps_its_transcripts_under_its_run_number(nightly):
    run, logs = nightly
    (logs / "old.log").write_text("from yesterday")
    os.utime(logs / "old.log", (time.time() - 86400, time.time() - 86400))
    result, _ = run("my-branch", SHA, "games", "--run", "77",
                    FAKE_RC="1", FAKE_TRANSCRIPT="q5a_b900n02_planetary.log")
    assert result.returncode == 1
    kept = logs / "runs" / "77" / "games"
    assert (kept / "q5a_b900n02_planetary.log").read_text() == "transcript\n"
    assert not (kept / "old.log").exists()
    assert "kept 1 transcript(s)" in result.stderr


def test_a_passing_run_keeps_nothing(nightly):
    run, logs = nightly
    result, _ = run("my-branch", SHA, "games", "--run", "78", FAKE_TRANSCRIPT="x.log")
    assert result.returncode == 0
    assert not (logs / "runs" / "78").exists()


def test_kept_runs_older_than_30_days_are_removed(nightly):
    run, logs = nightly
    old, recent = logs / "runs" / "10", logs / "runs" / "11"
    for d, age_days in ((old, 31), (recent, 29)):
        (d / "games").mkdir(parents=True)
        stamp = time.time() - age_days * 86400
        os.utime(d, (stamp, stamp))
    result, _ = run("my-branch", SHA, "games")
    assert result.returncode == 0, result.stderr
    assert not old.exists()
    assert recent.exists()
