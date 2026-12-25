"""rig.node.maintain: a dated PLANETARY that never reaches maintenance is
tried once more before the scenario fails (#281).

The rig itself runs on novatest-hl only; the retry logic is checked here with
the game run stubbed.
"""
import sys
from pathlib import Path

import pytest

LIVE = Path(__file__).resolve().parent / "live"
sys.path.insert(0, str(LIVE))

from rig import node as node_rig  # noqa: E402
from rig.layout import LEAGUES, NODES  # noqa: E402

DUD = b"dosemu banner\r\nredate: successfully installed!\r\nOverlay Manager\r\n"
MAINTAINED = DUD + b"Checking for Dead Empires\r\n"


@pytest.fixture
def runs(monkeypatch, tmp_path):
    """Stubs a game run: each call takes the next transcript from `outputs`."""
    calls, outputs = [], []

    def run(league, node, command, tag, date=None, **_):
        calls.append((command, tag, date))
        log = tmp_path / f"{tag}.log"
        log.write_bytes(outputs[len(calls) - 1])
        return log

    monkeypatch.setattr(node_rig, "run", run)
    monkeypatch.setattr(node_rig, "_read_log", lambda node, log: log.read_bytes())
    return calls, outputs


def test_a_run_that_maintains_is_not_repeated(runs):
    calls, outputs = runs
    outputs += [MAINTAINED]
    log = node_rig.maintain(LEAGUES["900B"], NODES[2], tag="m3", date="20261221")
    assert log.name == "m3.log"
    assert calls == [("PLANETARY", "m3", "20261221")]


def test_a_dud_run_is_tried_once_more(runs):
    calls, outputs = runs
    outputs += [DUD, MAINTAINED]
    log = node_rig.maintain(LEAGUES["900B"], NODES[2], tag="m3", date="20261221")
    assert log.name == "m3_try2.log"
    assert calls == [("PLANETARY", "m3", "20261221"), ("PLANETARY", "m3_try2", "20261221")]


def test_two_dud_runs_fail_naming_both_transcripts(runs):
    _, outputs = runs
    outputs += [DUD, DUD]
    with pytest.raises(RuntimeError) as err:
        node_rig.maintain(LEAGUES["900B"], NODES[2], tag="m3", date="20261221")
    text = str(err.value)
    assert "printed no 'Running Daily Maintenance' or" in text
    assert "m3.log" in text and "m3_try2.log" in text
    assert "Overlay Manager" in text


def test_any_one_maintenance_line_will_do(runs):
    """The 4 Hz repaint can miss a line, so each of the four counts alone."""
    for marker in node_rig.MAINTAINED:
        calls, outputs = runs
        calls.clear()
        outputs[:] = [DUD + marker + b"\r\n"]
        node_rig.maintain(LEAGUES["900B"], NODES[2], tag="m", date="20261221")
        assert len(calls) == 1


def test_a_single_marker_still_works_for_force_packet(runs):
    calls, outputs = runs
    outputs += [b"Outbound mail for 3\r\n"]
    node_rig._run_until(LEAGUES["900B"], NODES[2], "OUTBOUND", "f", None, node_rig.PACKED)
    assert len(calls) == 1
