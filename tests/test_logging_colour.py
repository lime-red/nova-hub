# tests/test_logging_colour.py - no ANSI in non-terminal output (#84)
#
# Under systemd stdout is the journal, not a terminal. Forced colour put ESC
# bytes in every line, and journald exports such a MESSAGE as an array of byte
# values, which reached OpenObserve as ["27","91",...] instead of text.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.logging_config import configure_logging, get_logger


def test_no_ansi_when_stdout_is_not_a_terminal(capsys):
    configure_logging("INFO")  # binds to pytest's captured, non-tty stdout
    get_logger("processing").warning("Routes command failed")

    out = capsys.readouterr().out
    assert "Routes command failed" in out
    assert "\x1b" not in out


# ── journald priority (#323) ─────────────────────────────────────────────

import logging

import pytest
import os

from backend import logging_config


def _as_journal(monkeypatch, stream):
    st = os.fstat(stream.fileno())
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")


def test_under_journald_every_line_carries_its_priority(tmp_path, monkeypatch):
    out = open(tmp_path / "journal", "w+")
    _as_journal(monkeypatch, out)
    monkeypatch.setattr(sys, "stdout", out)
    logging_config.configure_logging("INFO")
    log = get_logger("processing")
    log.info("routine")
    log.warning("odd")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        log.exception("it broke")
    logging_config.logger.remove()
    out.seek(0)
    lines = out.read().splitlines()
    assert any(l.startswith("<6>") and "routine" in l for l in lines)
    assert any(l.startswith("<4>") and "odd" in l for l in lines)
    assert any(l.startswith("<3>") and "it broke" in l for l in lines)
    # The traceback's lines are errors too, not info.
    assert any(l.startswith("<3>") and "RuntimeError: boom" in l for l in lines)
    assert all(l[:1] == "<" and l[2:3] == ">" for l in lines), lines


def test_off_the_journal_no_line_carries_a_priority(tmp_path, monkeypatch):
    out = open(tmp_path / "log", "w+")
    monkeypatch.setenv("JOURNAL_STREAM", "1:1")  # some other stream
    monkeypatch.setattr(sys, "stdout", out)
    logging_config.configure_logging("INFO")
    get_logger("processing").error("plain")
    logging_config.logger.remove()
    out.seek(0)
    text = out.read()
    assert "plain" in text and not text.startswith("<")


def test_uvicorns_handlers_on_the_journal_get_the_priority(tmp_path, monkeypatch):
    out = open(tmp_path / "journal", "w+")
    _as_journal(monkeypatch, out)
    other = open(tmp_path / "elsewhere", "w+")
    uv = logging.getLogger("uvicorn.error")
    on_journal, off_journal = logging.StreamHandler(out), logging.StreamHandler(other)
    on_journal.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    for h in (on_journal, off_journal):
        uv.addHandler(h)
    try:
        logging_config.configure_logging("INFO")
        logging_config.configure_logging("INFO")  # twice: one prefix, not two
        try:
            raise ValueError("bad")
        except ValueError:
            uv.exception("Exception in ASGI application")
    finally:
        for h in (on_journal, off_journal):
            uv.removeHandler(h)
        logging_config.logger.remove()
    out.seek(0)
    other.seek(0)
    lines = out.read().splitlines()
    assert lines[0] == "<3>ERROR: Exception in ASGI application"
    assert any(l == "<3>ValueError: bad" for l in lines)
    assert not any(l.startswith("<3><3>") for l in lines)
    assert other.read().startswith("Exception in ASGI application")


@pytest.mark.parametrize("text, expected", [
    ("a\nb\n", "<3>a\n<3>b\n"),
    ("before\x00after", "<3>before\x00<3>after"),     # journald ends an entry at NUL
    ("one\rentry\u2028still\n", "<3>one\rentry\u2028still\n"),   # but not at CR or U+2028
    ("", ""),
    ("x\n\ny", "<3>x\n<3>\n<3>y"),
])
def test_the_prefix_goes_where_journald_starts_an_entry(text, expected):
    assert logging_config.prefixed(text, "ERROR") == expected
