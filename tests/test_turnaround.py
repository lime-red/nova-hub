"""Turnaround per board, day by day (#185)."""
import datetime as dt
from types import SimpleNamespace

import pytest

from backend.core.clock import utcnow
from backend.models.database import Packet, ProcessingRun, ProcessingRunItem
from backend.services import turnaround
from tests.test_league_status import world  # noqa: F401  (fixture)

DAY = dt.datetime(2026, 12, 1)


def test_series_is_a_median_min_max_per_board_per_day():
    samples = [(2, DAY.replace(hour=1), 10.0), (2, DAY.replace(hour=2), 30.0),
               (2, DAY.replace(hour=3), 20.0), (3, DAY + dt.timedelta(days=1), 5.0),
               (3, DAY, 60.0 * 24 * 20)]           # 20 days: a board that was off
    s2, s3 = turnaround.series(samples)
    assert (s2.board, s2.n, s2.median) == (2, 3, 20.0)
    assert [vars(d) for d in s2.days] == [
        {"date": "2026-12-01", "median": 20.0, "min": 10.0, "max": 30.0, "n": 3}]
    assert (s3.board, s3.n, s3.dropped) == (3, 1, 1)
    assert s3.days[0].date == "2026-12-02"


def test_the_ceiling_is_three_days():
    three = 3 * 24 * 60.0
    (s,) = turnaround.series([(2, DAY, three), (2, DAY, three + 1)])
    assert (s.n, s.dropped) == (1, 1)


def _item(w, at, src, dst=1, kind="Recon Update", direction="in"):
    run = ProcessingRun(status="completed", started_at=at)
    w.db.add(run)
    w.db.flush()
    w.db.add(ProcessingRunItem(processing_run_id=run.id, league_id=w.bre.id, occurred_at=at,
                               direction=direction, item_type=kind, src_node=src, dst_node=dst))


def test_cycle_is_the_gap_between_a_boards_recon_updates_at_the_hub(world):
    w = world
    for hours in (0, 6, 18):
        _item(w, DAY + dt.timedelta(hours=hours), 2)
    _item(w, DAY + dt.timedelta(hours=6), 2)                    # same run twice: one
    _item(w, DAY + dt.timedelta(hours=3), 1, dst=2, direction="out")   # the hub's own
    _item(w, DAY + dt.timedelta(hours=4), 3, kind="Recon Request")
    w.db.commit()
    samples = turnaround.cycle_samples(w.db, w.bre, DAY - dt.timedelta(days=1), 1)
    assert sorted(samples) == [(2, DAY + dt.timedelta(hours=6), 360.0),
                               (2, DAY + dt.timedelta(hours=18), 720.0)]


def test_a_cycle_gap_that_began_before_the_window_is_still_found(world):
    # Off for 5 days: over the ceiling, so it must reach series() to be counted
    # as dropped, even though its start is before since - CEILING.
    w = world
    _item(w, DAY - dt.timedelta(days=5), 2)
    _item(w, DAY + dt.timedelta(hours=1), 2)
    w.db.commit()
    samples = turnaround.cycle_samples(w.db, w.bre, DAY, 1)
    assert [(b, round(m / 1440, 2)) for b, _, m in samples] == [(2, 5.04)]
    assert turnaround.series(samples)[0].dropped == 1


def test_pickup_is_the_wait_at_the_hub_before_the_board_took_it(world):
    w = world
    for name, dest, wait in [("555B0102.001", "02", 5), ("555B0103.001", "03", 90),
                             ("555B0201.001", "01", 999), ("BRNODES.555", "00", 999)]:
        w.db.add(Packet(filename=name, league_id=w.bre.id, source_bbs_index="01",
                        dest_bbs_index=dest, sequence_number=1, file_size=1, processed_at=DAY,
                        downloaded_at=DAY + dt.timedelta(minutes=wait)))
    w.db.add(Packet(filename="555B0102.002", league_id=w.bre.id, source_bbs_index="01",
                    dest_bbs_index="02", sequence_number=2, file_size=1, processed_at=DAY))
    w.db.commit()
    got = sorted(turnaround.pickup_samples(w.db, w.bre, DAY - dt.timedelta(days=1), 1))
    assert [(b, m) for b, _, m in got] == [(2, 5.0), (3, 90.0)]


def test_journey_is_send_to_result_at_the_hub_credited_to_the_target(world, monkeypatch):
    w = world
    at = DAY + dt.timedelta(hours=1)
    op = SimpleNamespace(is_gooie=False, expects_result=True,
                         send=SimpleNamespace(to_planet=3, at_hub=DAY), result_at_hub=at)
    unanswered = SimpleNamespace(is_gooie=False, expects_result=True,
                                 send=SimpleNamespace(to_planet=2, at_hub=DAY), result_at_hub=None)
    message = SimpleNamespace(is_gooie=False, expects_result=False, send=None, result_at_hub=None)
    to_hub = SimpleNamespace(is_gooie=False, expects_result=True,
                             send=SimpleNamespace(to_planet=1, at_hub=DAY), result_at_hub=at)
    attack = SimpleNamespace(to_planet=2, attack_at_hub=DAY, result_at_hub=DAY + dt.timedelta(minutes=30))
    monkeypatch.setattr(turnaround.traffic_trace, "events", lambda *a, **k: [])
    monkeypatch.setattr(turnaround.traffic_trace, "journeys",
                        lambda _: [op, unanswered, message, to_hub])
    monkeypatch.setattr(turnaround.attack_trace, "journeys", lambda *a, **k: [attack])
    got = turnaround.journey_samples(w.db, w.bre, DAY - dt.timedelta(days=1), 1)
    assert sorted((b, m) for b, _, m in got) == [(2, 30.0), (3, 60.0)]


def test_ib_has_no_turnaround_here(world):
    with pytest.raises(ValueError, match="BRE and FE only"):
        turnaround.for_league(world.db, world.ib, "cycle", DAY, 1)


def test_the_endpoint_names_each_board(world):
    w = world
    now = utcnow()
    for hours in (12, 6, 0):
        _item(w, now - dt.timedelta(hours=hours), 3)
    w.db.commit()
    r = w.http.get(f"/management/api/v1/leagues/{w.bre.id}/turnaround?measure=cycle&days=7")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["measure_label"].startswith("Game cycle")
    [bravo] = body["series"]
    assert (bravo["bbs_index"], bravo["bbs_name"], bravo["n"], bravo["median"]) == (3, "Bravo", 2, 360.0)
    assert w.http.get(f"/management/api/v1/leagues/{w.bre.id}/turnaround?measure=nope").status_code == 400
    assert w.http.get(f"/management/api/v1/leagues/{w.ib.id}/turnaround").status_code == 400
