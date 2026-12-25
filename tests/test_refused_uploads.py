"""A refused Immortal Barons upload is kept for whoever asks why (#296).

IB names a packet once for ever, so different bytes under a known name are
refused with 409. The refused body is kept beside a record, a repeat of the
same bytes only counts, at most 50 different bodies per league and board are
kept, and they age out with packet_retention_days. None of it may change the
409.
"""
import json
import os
import time

import pytest

from backend.core.config import get_config
from backend.services import refused_uploads
from backend.services.retention_service import RetentionService
from tests.test_immortal_barons import hub, ib_name, upload  # noqa: F401 - the fixture

FIRST, SECOND = b'{"Seq": 2}', b'{"Seq": 2, "forged": true}'


def _kept(hub, source="02"):
    directory = hub["data"] / "packets" / "refused" / "555I" / source
    if not directory.is_dir():
        return {}
    return {p.stem: json.loads(p.read_text()) for p in directory.glob("*.json")}


def _collide(hub, body, seq=2):
    name = ib_name(2, seq, 3)
    upload(hub, "A", name, FIRST)   # the hub's copy (a repeat of it is a 200)
    r = upload(hub, "A", name, body)
    assert r.status_code == 409, r.text
    return name.upper()


def test_a_first_collision_keeps_the_refused_body_and_its_record(hub):
    name = _collide(hub, SECOND)
    kept = _kept(hub)
    assert len(kept) == 1
    (sha, record), = kept.items()
    body = hub["data"] / "packets" / "refused" / "555I" / "02" / f"{sha}.brp"
    assert body.read_bytes() == SECOND
    assert record["filename"] == name
    assert (record["league"], record["source"], record["dest"]) == ("555I", "02", "03")
    assert record["client"] == "board_A" and record["remote"]
    assert record["count"] == 1 and record["first_seen"] == record["last_seen"]
    assert record["size"] == len(SECOND)
    assert record["existing_size"] == len(FIRST) and record["existing_packet_id"]
    assert record["existing_sha256"] != record["sha256"]
    # The hub's own copy is untouched.
    assert (hub["data"] / "packets" / "inbound" / name).read_bytes() == FIRST


def test_the_same_bytes_again_are_counted_not_stored_again(hub):
    _collide(hub, SECOND)
    first_seen = next(iter(_kept(hub).values()))["first_seen"]
    r = upload(hub, "A", ib_name(2, 2, 3), SECOND)
    assert r.status_code == 409
    kept = _kept(hub)
    assert len(kept) == 1
    record = next(iter(kept.values()))
    assert record["count"] == 2
    assert record["first_seen"] == first_seen
    assert len(list((hub["data"] / "packets" / "refused" / "555I" / "02").glob("*.brp"))) == 1


def test_a_different_body_under_the_same_name_is_kept_too(hub):
    _collide(hub, SECOND)
    r = upload(hub, "A", ib_name(2, 2, 3), b'{"Seq": 2, "third": 1}')
    assert r.status_code == 409
    assert {rec["size"] for rec in _kept(hub).values()} == {len(SECOND), len(b'{"Seq": 2, "third": 1}')}


def test_no_more_than_the_cap_per_board_and_the_oldest_goes(tmp_path, monkeypatch):
    monkeypatch.setattr(refused_uploads, "KEEP_PER_BOARD", 3)
    directory = refused_uploads.board_dir(tmp_path, "555I", "02")
    for n in range(5):
        refused_uploads.keep(tmp_path, league="555I", filename=f"N{n}", source="02", dest="03",
                             content=f"body {n}".encode(), client="c", remote="r",
                             existing_id=1, existing_checksum="x", existing_size=1,
                             retention_days=30, packet_days=14)
        # Make the order unambiguous whatever the filesystem's clock grain.
        for record in directory.glob("*.json"):
            if json.loads(record.read_text())["filename"] == f"N{n}":
                stamp = time.time() - 100 + n
                os.utime(record, (stamp, stamp))
    names = sorted(json.loads(p.read_text())["filename"] for p in directory.glob("*.json"))
    assert names == ["N2", "N3", "N4"]
    assert len(list(directory.glob("*.brp"))) == 3


def test_retention_removes_kept_copies_older_than_packet_retention(hub):
    _collide(hub, SECOND)
    _collide(hub, b'{"Seq": 3, "x": 1}', seq=3)
    directory = hub["data"] / "packets" / "refused" / "555I" / "02"
    old = next(p for p in directory.glob("*.json") if json.loads(p.read_text())["filename"]
               == ib_name(2, 2, 3).upper())
    aged = time.time() - 20 * 86400
    os.utime(old, (aged, aged))
    db = hub["Session"]()
    try:
        result = RetentionService(db, 30, data_dir=hub["data"], packet_days=14).purge()
    finally:
        db.close()
    assert result["refused_files"] == 1
    assert not old.exists() and not old.with_suffix(".brp").exists()
    assert [r["filename"] for r in _kept(hub).values()] == [ib_name(2, 3, 3).upper()]


def test_retention_off_removes_nothing(hub):
    _collide(hub, SECOND)
    for record in (hub["data"] / "packets" / "refused").rglob("*.json"):
        os.utime(record, (0, 0))
    db = hub["Session"]()
    try:
        result = RetentionService(db, 30, data_dir=hub["data"], packet_days=0).purge()
    finally:
        db.close()
    assert result["refused_files"] == 0
    assert len(_kept(hub)) == 1


@pytest.mark.parametrize("setting", ["retention_days", "packet_retention_days"])
def test_with_retention_off_nothing_is_kept(hub, monkeypatch, setting):
    """Keeping for ever is not on offer."""
    monkeypatch.setattr(get_config().processing, setting, 0)
    _collide(hub, SECOND)
    assert not (hub["data"] / "packets" / "refused").exists()


def test_a_folder_that_cannot_be_written_still_gives_the_409(hub, caplog):
    # A file where the folder should be: mkdir fails.
    (hub["data"] / "packets").mkdir(parents=True, exist_ok=True)
    (hub["data"] / "packets" / "refused").write_text("not a folder")
    _collide(hub, SECOND)
    assert (hub["data"] / "packets" / "refused").read_text() == "not a folder"


def test_keep_never_raises(tmp_path, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(refused_uploads, "_keep", broken)
    assert refused_uploads.keep(tmp_path, league="555I", filename="N", source="02", dest="03",
                                content=b"x", client="c", remote="r", existing_id=1,
                                existing_checksum=None, existing_size=None,
                                retention_days=30, packet_days=14) is None


def _keep_one(data_dir, content=b"body", filename="N"):
    return refused_uploads.keep(data_dir, league="555I", filename=filename, source="02",
                                dest="03", content=content, client="c", remote="r",
                                existing_id=1, existing_checksum="x", existing_size=1,
                                retention_days=30, packet_days=14)


def test_a_record_that_cannot_be_written_takes_its_body_with_it(tmp_path, monkeypatch):
    real = refused_uploads._write_atomic

    def no_records(path, data):
        if path.suffix == ".json":
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(refused_uploads, "_write_atomic", no_records)
    assert _keep_one(tmp_path) is None  # logged, never raised
    directory = refused_uploads.board_dir(tmp_path, "555I", "02")
    assert list(directory.glob("*.brp")) == []


def test_bodies_without_records_are_swept_by_the_next_keep_and_by_retention(tmp_path):
    from datetime import timedelta
    from backend.core.clock import utcnow
    directory = refused_uploads.board_dir(tmp_path, "555I", "02")
    directory.mkdir(parents=True)
    (directory / ("a" * 64 + ".brp")).write_bytes(b"orphan")
    (directory / ".x.brp.123.part").write_bytes(b"half")
    _keep_one(tmp_path)
    assert sorted(p.suffix for p in directory.iterdir() if p.name != ".lock") == [".brp", ".json"]

    (directory / ("b" * 64 + ".brp")).write_bytes(b"orphan2")
    # Fresh, but without a record nothing would ever remove it: retention does.
    assert refused_uploads.preview_refused(tmp_path, utcnow() - timedelta(days=14)) == (1, 7)
    assert refused_uploads.purge_refused(tmp_path, utcnow() - timedelta(days=14)) == (1, 7)
    assert len(list(directory.glob("*.brp"))) == 1  # the recorded one stays


def test_retention_waits_for_a_keep_under_way_on_the_same_board(tmp_path):
    """The age check and the removal happen under the board lock, so a copy
    seen again meanwhile is judged by its new time, not deleted."""
    import threading
    from datetime import timedelta
    from backend.core.clock import utcnow
    _keep_one(tmp_path)
    directory = refused_uploads.board_dir(tmp_path, "555I", "02")
    record = next(directory.glob("*.json"))
    aged = time.time() - 20 * 86400
    os.utime(record, (aged, aged))

    result = {}
    with refused_uploads._board_lock(directory):
        t = threading.Thread(target=lambda: result.setdefault(
            "purged", refused_uploads.purge_refused(tmp_path, utcnow() - timedelta(days=14))))
        t.start()
        time.sleep(0.3)
        assert t.is_alive()        # blocked on the lock
        os.utime(record, None)     # seen again while retention waited
    t.join(5)
    assert result["purged"] == (0, 0)
    assert record.exists() and record.with_suffix(".brp").exists()


def test_the_retention_preview_counts_what_the_purge_removes(hub):
    _collide(hub, SECOND)
    for record in (hub["data"] / "packets" / "refused").rglob("*.json"):
        aged = time.time() - 20 * 86400
        os.utime(record, (aged, aged))
    db = hub["Session"]()
    try:
        service = RetentionService(db, 30, data_dir=hub["data"], packet_days=14)
        preview = service.preview()
        result = service.purge()
    finally:
        db.close()
    assert preview["refused_files"] == result["refused_files"] == 1
    assert preview["refused_bytes"] == result["refused_bytes"] > 0


def test_the_upload_keeps_the_copy_off_the_event_loop(hub, monkeypatch):
    # It may wait on the board lock behind retention: never on the loop (F4).
    import asyncio
    seen = []

    def keep(*a, **k):
        try:
            asyncio.get_running_loop()
            seen.append("on the loop")
        except RuntimeError:
            seen.append("in a thread")

    monkeypatch.setattr(refused_uploads, "keep", keep)
    _collide(hub, SECOND)
    assert seen == ["in a thread"]


def test_keep_gives_up_on_a_board_locked_too_long(tmp_path, monkeypatch, caplog):
    # The 409 is never held up for long behind retention (F5).
    monkeypatch.setattr(refused_uploads, "KEEP_LOCK_WAIT", 0.3)
    directory = refused_uploads.board_dir(tmp_path, "555I", "02")
    start = time.monotonic()
    with refused_uploads._board_lock(directory):
        assert _keep_one(tmp_path) is None
    assert 0.25 <= time.monotonic() - start < 3
    assert list(directory.glob("*.brp")) == []
    assert _keep_one(tmp_path) is not None  # free again: kept


def test_the_upload_hands_back_its_session_before_keeping(hub, monkeypatch):
    # Waiting on the copy must not hold a pooled database connection (F5): no
    # session may still be in a transaction while keep() runs.
    from sqlalchemy.orm.session import _sessions
    seen = []
    # The fixture's own setup session may be open throughout: not the request's.
    before = {id(s) for s in list(_sessions.values()) if s.in_transaction()}

    def keep(*a, **k):
        seen.append([s for s in list(_sessions.values())
                     if s.in_transaction() and id(s) not in before])

    monkeypatch.setattr(refused_uploads, "keep", keep)
    _collide(hub, SECOND)
    assert seen == [[]]
