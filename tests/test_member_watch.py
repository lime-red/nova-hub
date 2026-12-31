"""member_watch: one log line per change of a member board's League Status.

The world is test_league_status's: 555B with the hub at 01, Alpha at 02 and
Bravo at 03; 902I with Alpha at 02. Nobody has polled anything yet.
"""
import pytest
from loguru import logger

from backend.services import member_watch
from tests.test_league_status import (  # noqa: F401  (world is a fixture)
    _answering, _healthy_game, _ib_packet, _poll, world,
)


@pytest.fixture
def logs():
    records = []
    sink = logger.add(lambda m: records.append(m.record), level="DEBUG")
    yield records
    logger.remove(sink)


def _lines(records, level):
    return [r["message"] for r in records
            if r["level"].name == level and r["message"].startswith("Member status:")]


def _config(w):
    return {"server": {"data_dir": str(w.data_dir)}, "hub": {"bbs_index": "01"}}


def test_a_state_is_logged_when_it_starts_and_not_again(world, logs):
    w = world
    seen = member_watch.check(w.db, _config(w), {})
    assert sorted(_lines(logs, "WARNING")) == [
        "Member status: 555B 02 alpha is not_polling: Never polled this league "
        "(no poll recorded yet)",
        "Member status: 555B 03 bravo is not_polling: Never polled this league "
        "(no poll recorded yet)",
        "Member status: 902I 02 alpha is not_polling: Never polled this league "
        "(no poll recorded yet)",
    ]
    logs.clear()
    seen = member_watch.check(w.db, _config(w), seen)
    assert _lines(logs, "WARNING") == [] and _lines(logs, "INFO") == []


def test_coming_back_to_ok_is_logged_once(world, logs):
    w = world
    seen = member_watch.check(w.db, _config(w), {})
    logs.clear()
    _poll(w, w.bre.id)
    _healthy_game(w)
    seen = member_watch.check(w.db, _config(w), seen)
    assert _lines(logs, "INFO") == ["Member status: 555B 02 alpha is ok again (was not_polling)"]
    assert _lines(logs, "WARNING") == []
    logs.clear()
    member_watch.check(w.db, _config(w), seen)
    assert _lines(logs, "INFO") == []


def test_a_board_first_seen_ok_is_not_logged(world, logs):
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    member_watch.check(w.db, _config(w), {})
    assert not any("555B 02" in line for line in _lines(logs, "WARNING") + _lines(logs, "INFO"))


def test_the_hubs_own_membership_is_not_watched(world, logs):
    w = world
    member_watch.check(w.db, _config(w), {})
    assert not any(" 01 hub " in line for line in _lines(logs, "WARNING"))


def test_an_inactive_league_is_not_watched(world, logs):
    w = world
    w.ib.is_active = False
    w.db.commit()
    member_watch.check(w.db, _config(w), {})
    assert not any("902I" in line for line in _lines(logs, "WARNING"))


def test_rules_pending_is_not_warned_of_and_not_recovered_from(world, logs):
    """#367 F1: a board waiting on the hub's next packet after an update needs
    no attention, so neither entering nor leaving it is logged."""
    w = world
    _poll(w, w.bre.id)
    _healthy_game(w)
    _answering(w)
    seen = member_watch.check(w.db, _config(w), {})
    logs.clear()
    from backend.core.clock import utcnow
    _ib_packet(w, "L902-2-2-0.BRP", "02", "01", {
        "FromBoard": "Alpha #1", "Version": "0.3.2", "Ruleset": "9d74df21", "Protocol": 6,
        "TimeChecks": [{"From": "Alpha #1", "To": "Nova Hub",
                        "Sent": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}]})
    seen = member_watch.check(w.db, _config(w), seen)
    assert seen[(w.ib.id, w.alpha.id)] == ("ok", None)
    from backend.services import game_status
    states = {r.client.id: r.state
              for r in game_status.for_league(w.db, w.ib, 1, w.data_dir, _config(w))}
    assert states[w.alpha.id] == "rules_pending"
    assert _lines(logs, "WARNING") == [] and _lines(logs, "INFO") == []
