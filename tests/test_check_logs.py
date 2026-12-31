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


def _run(*args, env=None):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True,
                          text=True, timeout=30, env=env)


FAKE_JOURNALCTL = """#!{python}
# Records its arguments; prints $FAKE_LOG's lines as journalctl -o json
# would, at priority 6, or 3 for a line also in $FAKE_ERR_LOG. Fails when
# $FAKE_FAIL is set, warns on stderr (exit 0) when $FAKE_WARN is.
import json, os, sys
open({args!r}, "w").write("".join(a + "\\n" for a in sys.argv[1:]))
if os.environ.get("FAKE_FAIL"):
    print("no access", file=sys.stderr)
    sys.exit(1)
if os.environ.get("FAKE_WARN"):
    print("Hint: You are currently not seeing messages from other users and the system.",
          file=sys.stderr)
unescape = lambda v: v.encode().decode("unicode_escape")
errors = set(unescape(os.environ.get("FAKE_ERR_LOG", "")).splitlines())
for n, line in enumerate(unescape(os.environ.get("FAKE_LOG", "")).splitlines()):
    print(json.dumps({{"__REALTIME_TIMESTAMP": str(1798700000000000 + n), "PRIORITY":
                      "3" if line in errors else "6", "MESSAGE": line}}))
"""


@pytest.fixture
def journal(tmp_path):
    """A journalctl on PATH (FAKE_JOURNALCTL) that records its arguments."""
    import sys
    args = tmp_path / "args"
    fake = tmp_path / "journalctl"
    fake.write_text(FAKE_JOURNALCTL.format(python=sys.executable, args=str(args)))
    fake.chmod(0o755)

    def run(*argv, **env):
        full = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", **env}
        result = _run(*argv, env=full)
        return result, args.read_text().splitlines() if args.exists() else None

    run.path = f"{tmp_path}{os.pathsep}{os.environ['PATH']}"
    return run


def test_a_clean_journal_passes(journal):
    result, _ = journal(FAKE_LOG="INFO started\\nINFO ok\\n")
    assert result.returncode == 0, result.stderr
    assert "no error lines in nova-hub since 10 min ago (2 lines read)" in result.stdout


@pytest.mark.parametrize("line", [
    "2026-12-25 10:00:00 | ERROR | backend.services: boom",
    "Traceback (most recent call last):",
    "2026-12-25 10:00:00 | CRITICAL | main: down",
    "ERROR:    Exception in ASGI application",
])
def test_each_kind_of_error_line_is_found(journal, line):
    result, _ = journal(FAKE_LOG=f"INFO before\\n{line}\\nINFO after\\n")
    assert result.returncode == 1
    assert "1 error line(s) in nova-hub" in result.stdout
    assert line in result.stdout


def test_only_the_last_lines_are_shown(journal):
    log = "".join(f"| ERROR | number {n}\\n" for n in range(30))
    result, _ = journal("--lines", "3", FAKE_LOG=log)
    assert result.returncode == 1
    assert "30 error line(s)" in result.stdout
    assert "number 29" in result.stdout and "number 27" in result.stdout
    assert "number 26" not in result.stdout


def test_a_journal_read_that_warns_is_not_reported_clean(journal):
    """F2 on PR #319: journalctl exits 0 while hiding what the user may not see."""
    result, _ = journal(FAKE_WARN="1", FAKE_LOG="| ERROR | hidden from this user? no: shown\\n")
    assert result.returncode == 2
    assert "journalctl warned" in result.stderr
    assert "Hint:" in result.stderr


def test_user_reads_the_user_units_journal(journal):
    """F3 on PR #319: deploy.sh --here restarts a user unit."""
    result, args = journal("--user", "--since", "now", FAKE_LOG="ok\\n")
    assert result.returncode == 0, result.stderr
    assert args == ["--user", "-u", "nova-hub", "--since", "now", "-o", "json", "--all", "--output-fields=PRIORITY,MESSAGE", "--no-pager"]
    assert "(user unit)" in result.stdout


def test_over_ssh_the_script_runs_remotely_from_stdin(journal):
    """The documented ssh form: `sh -s -- ARGS < check-logs.sh`. Its exit
    status is the script's, so a failed read on the host is not lost."""
    script = SCRIPT.read_text()
    for env, code in (({"FAKE_LOG": "ok\\n"}, 0), ({"FAKE_FAIL": "1"}, 2)):
        full = {**os.environ, "PATH": journal.path, **env}
        result = subprocess.run(["sh", "-s", "--", "--since", "02:29:45"], input=script,
                                capture_output=True, text=True, timeout=30, env=full)
        assert result.returncode == code, (env, result.stderr)


def test_on_the_host_it_reads_the_units_journal_since_the_time(journal):
    result, args = journal("--since", "02:29:45", FAKE_LOG="ok\\n")
    assert result.returncode == 0, result.stderr
    assert args == ["-u", "nova-hub", "--since", "02:29:45", "-o", "json", "--all", "--output-fields=PRIORITY,MESSAGE", "--no-pager"]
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


@pytest.mark.parametrize("argv", [("--since",), ("--lines", "x"), ("-",), ("--bogus",)])
def test_bad_arguments_exit_2(argv):
    assert _run(*argv).returncode == 2


def test_the_documented_check_puts_no_pattern_on_the_ssh_command_line():
    """README's ssh form, the one an agent copies, carries no pattern word and
    runs the script on the host."""
    readme = (SCRIPT.parent.parent / "README.md").read_text()
    ssh_lines = [line for line in readme.splitlines() if line.startswith("ssh novahub-vtr")]
    assert ssh_lines, "README no longer documents the ssh form of the check"
    for line in ssh_lines:
        assert not any(word in line for word in PATTERN_WORDS), line
        assert "< deploy/check-logs.sh" in line, line


def test_a_line_journald_holds_at_err_counts_whatever_its_words(journal):
    """#323: the hub marks its errors' priority, so no words are needed."""
    log = "INFO started\\nsomething broke, quietly\\nINFO after\\n"
    result, _ = journal(FAKE_LOG=log, FAKE_ERR_LOG="something broke, quietly\\n")
    assert result.returncode == 1
    assert "1 error line(s)" in result.stdout
    assert "something broke, quietly" in result.stdout


def test_a_line_found_both_ways_counts_once_in_order(journal):
    log = "| ERROR | first\\nok\\nTraceback (most recent call last):\\n"
    result, _ = journal(FAKE_LOG=log, FAKE_ERR_LOG="| ERROR | first\\n")
    assert "2 error line(s)" in result.stdout
    assert result.stdout.index("first") < result.stdout.index("Traceback")


def test_a_message_journald_stored_as_bytes_is_read(journal, tmp_path):
    """journald exports a MESSAGE with control bytes as a list of byte values."""
    fake = tmp_path / "journalctl"
    fake.write_text("#!/bin/sh\n"
                    'echo \'{"__REALTIME_TIMESTAMP":"1798700000000000","PRIORITY":"6",'
                    '"MESSAGE":[27,91,51,49,109,69,82,82,79,82]}\'\n')
    result, _ = journal()
    assert result.returncode == 1
    assert "1 error line(s)" in result.stdout


def test_a_long_message_reaches_the_check_whole(journal):
    """F3 on #391: without --all, -o json writes a field over 4096 bytes as null."""
    line = "| ERROR | " + "x" * 5000
    result, args = journal(FAKE_LOG=line)
    assert "--all" in args
    assert result.returncode == 1
    assert "x" * 5000 in result.stdout


def test_a_journal_that_is_not_json_is_not_reported_clean(journal, tmp_path):
    fake = tmp_path / "journalctl"
    fake.write_text("#!/bin/sh\necho 'Dec 31 nova-hub: plain text'\n")
    result, _ = journal()
    assert result.returncode == 2
    assert "could not parse the journal" in result.stderr
