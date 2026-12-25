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
