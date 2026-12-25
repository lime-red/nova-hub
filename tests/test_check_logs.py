"""deploy/check-logs.sh, the post-deploy log check (#283).

The error pattern must live in the script, never on a command line: tailscaled
logs every ssh command line to the host's journal, where the alert read the
pattern as an error.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "check-logs.sh"
PATTERN_WORDS = ("ERROR", "Traceback", "CRITICAL")


def _run(*args, stdin="", env=None):
    return subprocess.run(["sh", str(SCRIPT), *args], input=stdin, capture_output=True,
                          text=True, timeout=30, env=env)


def test_a_clean_log_passes():
    result = _run("-", stdin="Dec 25 nova-hub[1]: INFO started\nDec 25 nova-hub[1]: INFO ok\n")
    assert result.returncode == 0, result.stderr
    assert "no error lines in stdin (2 lines read)" in result.stdout


@pytest.mark.parametrize("line", [
    "2026-12-25 10:00:00 | ERROR | backend.services: boom",
    "Traceback (most recent call last):",
    "2026-12-25 10:00:00 | CRITICAL | main: down",
    "ERROR:    Exception in ASGI application",
])
def test_each_kind_of_error_line_is_found(line):
    result = _run("-", stdin=f"INFO before\n{line}\nINFO after\n")
    assert result.returncode == 1
    assert "1 error line(s) in stdin" in result.stdout
    assert line in result.stdout


def test_only_the_last_lines_are_shown():
    log = "".join(f"| ERROR | number {n}\n" for n in range(30))
    result = _run("--lines", "3", "-", stdin=log)
    assert result.returncode == 1
    assert "30 error line(s)" in result.stdout
    assert "number 29" in result.stdout and "number 27" in result.stdout
    assert "number 26" not in result.stdout


@pytest.fixture
def journal(tmp_path):
    """A journalctl on PATH that records its arguments and prints $FAKE_LOG,
    or fails when $FAKE_FAIL is set."""
    args = tmp_path / "args"
    fake = tmp_path / "journalctl"
    fake.write_text("#!/bin/sh\n"
                    f'printf "%s\\n" "$@" > {args}\n'
                    '[ -z "${FAKE_FAIL:-}" ] || { echo "no access" >&2; exit 1; }\n'
                    'printf "%b" "${FAKE_LOG:-}"\n')
    fake.chmod(0o755)

    def run(*argv, **env):
        full = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", **env}
        result = _run(*argv, env=full)
        return result, args.read_text().splitlines() if args.exists() else None

    return run


def test_on_the_host_it_reads_the_units_journal_since_the_time(journal):
    result, args = journal("--since", "02:29:45", FAKE_LOG="ok\\n")
    assert result.returncode == 0, result.stderr
    assert args == ["-u", "nova-hub", "--since", "02:29:45", "--no-pager"]
    assert "nova-hub since 02:29:45" in result.stdout


def test_the_pattern_is_never_on_journalctls_command_line(journal):
    """The point of the script: nothing it runs carries the error words."""
    _, args = journal("--since", "02:29:45", "--unit", "nova-hub")
    for word in PATTERN_WORDS:
        assert not any(word in a for a in args), args


def test_a_journal_that_cannot_be_read_is_not_reported_clean(journal):
    result, _ = journal("--since", "02:29:45", FAKE_FAIL="1")
    assert result.returncode == 2
    assert "could not read the journal of nova-hub" in result.stderr
    assert "no error lines" not in result.stdout


@pytest.mark.parametrize("argv", [("--since",), ("--lines", "x", "-"), ("--bogus",)])
def test_bad_arguments_exit_2(argv):
    assert _run(*argv).returncode == 2


def test_the_documented_check_puts_no_pattern_on_the_ssh_command_line():
    """README's ssh form, the one an agent copies: the words may appear only
    after the pipe, which runs locally."""
    readme = (SCRIPT.parent.parent / "README.md").read_text()
    ssh_lines = [line for line in readme.splitlines() if line.startswith("ssh novahub-vtr")]
    assert ssh_lines, "README no longer documents the ssh form of the check"
    for line in ssh_lines:
        remote = line.split("|", 1)[0]
        assert not any(word in remote for word in PATTERN_WORDS), line
