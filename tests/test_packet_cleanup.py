"""Dismissing what the hub's game threw away, and discarding a held IB packet (#417)."""
import os
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.clock import utcnow
from backend.core.security import get_current_user
from backend.models.database import AuditEvent, Client, Packet, SysopUser
from backend.services import discarded_packets
from backend.services.retention_service import RetentionService
from main import management_app
from tests.test_game_refused import _member_status, _say, body
from tests.test_game_reset import BASE, api, ib_api  # noqa: F401
from tests.test_immortal_barons import IB, hub, ib_name, run_batch, upload  # noqa: F401

HELD = "L902-2-1-0.brp"


# -- dismiss -------------------------------------------------------------------

def _refused(hub):
    """A packet from Board A that the hub's IB refused: (its name, its row id)."""
    db = hub["db"]
    db.query(Client).filter(Client.client_id == "board_A").one().bbs_name = "Board Alpha"
    db.commit()
    IB.generate_nodelist(db, hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    _say(hub, 'A packet from node 2 named its board "Board A", but the roster calls\n'
              '  node 2 "Board Alpha", so it was refused. The two must match exactly.\n')
    run_batch(hub)
    s = hub["Session"]()
    pid = s.query(Packet).filter(Packet.filename == name.upper()).one().id
    s.close()
    return name.upper(), pid


def test_a_dismissed_refusal_leaves_member_status_and_the_row_keeps_it(hub):
    name, pid = _refused(hub)
    alpha = _member_status(hub)["Board Alpha"]
    assert alpha["state"] == "packet_refused"
    assert alpha["game"]["ignored"][0]["id"] == pid

    r = hub["http"].post(f"/management/api/v1/leagues/{hub['league'].id}/ignored/dismiss",
                         json={"packet_ids": [pid]})
    assert r.status_code == 200, r.text
    assert r.json() == {"dismissed": 1}

    alpha = _member_status(hub)["Board Alpha"]
    assert alpha["state"] != "packet_refused"      # no longer counts towards its state
    assert alpha["game"]["ignored"] == []
    s = hub["Session"]()
    p = s.get(Packet, pid)
    assert p.game_ignored_run_id is not None and p.game_ignored_reason   # the mark stays
    assert p.game_ignore_dismissed_at is not None and p.game_ignore_dismissed_by
    entry = s.query(AuditEvent).filter(AuditEvent.action == "packet.ignore_dismissed").one()
    assert name in entry.detail
    s.close()

    # Again: nothing left to dismiss, and no second audit entry.
    r = hub["http"].post(f"/management/api/v1/leagues/{hub['league'].id}/ignored/dismiss",
                         json={"packet_ids": [pid]})
    assert r.json() == {"dismissed": 0}
    s = hub["Session"]()
    assert s.query(AuditEvent).filter(AuditEvent.action == "packet.ignore_dismissed").count() == 1
    s.close()


def test_dismiss_touches_only_this_leagues_marked_packets(api):  # noqa: F811
    from backend.models.database import League
    client, db, _ = api
    mine = League(league_id="013", game_type="B", name="013B", is_active=True)
    other = League(league_id="014", game_type="B", name="014B", is_active=True)
    db.add_all([mine, other])
    db.commit()
    now = utcnow()

    def packet(league, name, marked):
        p = Packet(league_id=league.id, filename=name, source_bbs_index="02", dest_bbs_index="01",
                   sequence_number=1, file_size=1, checksum="x", uploaded_at=now, processed_at=now,
                   game_ignored_run_id=7 if marked else None)
        db.add(p)
        db.commit()
        return p.id

    ours = packet(mine, "013B0201.001", True)
    unmarked = packet(mine, "013B0201.002", False)
    theirs = packet(other, "014B0201.001", True)
    r = client.post(f"{BASE}/{mine.id}/ignored/dismiss", json={"packet_ids": [ours, unmarked, theirs]})
    assert r.status_code == 200, r.text
    assert r.json() == {"dismissed": 1}
    db.expire_all()
    assert db.get(Packet, ours).game_ignore_dismissed_by == "mantis"
    assert db.get(Packet, unmarked).game_ignore_dismissed_at is None
    assert db.get(Packet, theirs).game_ignore_dismissed_at is None

    assert client.post(f"{BASE}/{mine.id}/ignored/dismiss", json={"packet_ids": []}).status_code == 422
    assert client.post(f"{BASE}/99999/ignored/dismiss", json={"packet_ids": [ours]}).status_code == 404


@pytest.fixture
def not_admin():
    saved = management_app.dependency_overrides.get(get_current_user)
    management_app.dependency_overrides[get_current_user] = lambda: SysopUser(
        id=2, username="sysop", hashed_password="x", is_superuser=False)
    yield
    management_app.dependency_overrides[get_current_user] = saved


def test_only_an_admin_may_dismiss_or_discard(ib_api, not_admin):  # noqa: F811
    c = ib_api.client
    assert c.post(f"{BASE}/{ib_api.lid}/ignored/dismiss", json={"packet_ids": [1]}).status_code == 403
    assert c.delete(f"{BASE}/{ib_api.lid}/ib-game/held/{HELD}").status_code == 403
    assert (ib_api.folder / "held" / HELD).exists()


# -- discard a held packet -----------------------------------------------------

@pytest.fixture
def cleanup(ib_api, monkeypatch):  # noqa: F811
    from backend.api.management import packet_cleanup
    from backend.api.management import game_reset as game_reset_api
    monkeypatch.setattr(packet_cleanup, "get_config", game_reset_api.get_config)
    raw = game_reset_api.get_config()._raw
    return SimpleNamespace(**vars(ib_api), data=Path(raw["server"]["data_dir"]))


def test_discarding_a_held_packet_moves_it_out_of_the_game_and_audits_it(cleanup):
    c = cleanup.client
    assert [h["file"] for h in c.get(f"{BASE}/{cleanup.lid}/ib-game").json()["held"]] == [HELD]
    r = c.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}")
    assert r.status_code == 200, r.text
    kept = cleanup.data / "packets" / "discarded" / "902I" / HELD
    assert r.json() == {"file": HELD, "kept_as": str(kept)}
    assert kept.is_file() and not (cleanup.folder / "held" / HELD).exists()
    assert c.get(f"{BASE}/{cleanup.lid}/ib-game").json()["held"] == []
    entry = cleanup.db.query(AuditEvent).filter(AuditEvent.action == "packet.held_discarded").one()
    assert HELD in entry.detail and entry.actor == "mantis"
    # Gone now: a second try is told so.
    assert c.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}").status_code == 404


def test_a_second_packet_of_the_same_name_does_not_replace_the_first(cleanup):
    c = cleanup.client
    c.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}")
    (cleanup.folder / "held" / HELD).write_text("again")
    assert c.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}").status_code == 200
    kept = cleanup.data / "packets" / "discarded" / "902I"
    assert sorted(p.name for p in kept.iterdir()) == [HELD, HELD + ".1"]
    assert (kept / (HELD + ".1")).read_text() == "again"


@pytest.mark.parametrize("name", ["..%2Fworld.json", ".hidden.brp", "world.json", "a%2Fb.brp"])
def test_only_a_held_packet_name_is_accepted(cleanup, name):
    r = cleanup.client.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{name}")
    assert r.status_code in (400, 404), r.text
    assert (cleanup.folder / "world.json").exists()
    assert (cleanup.folder / "held" / HELD).exists()


def test_discard_is_refused_while_the_games_run(cleanup):
    from backend.services.processing_service import _processing_lock
    assert _processing_lock.acquire(blocking=False)
    try:
        r = cleanup.client.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}")
    finally:
        _processing_lock.release()
    assert r.status_code == 409
    assert (cleanup.folder / "held" / HELD).exists()
    assert not _processing_lock.locked()


def test_a_failed_move_answers_500_and_releases_the_lock(cleanup, monkeypatch):
    from backend.services.processing_service import _processing_lock

    def broken(*a, **k):
        raise OSError("disk on fire")
    monkeypatch.setattr(discarded_packets, "discard_held", broken)
    r = cleanup.client.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}")
    assert r.status_code == 500
    assert not _processing_lock.locked()


def test_a_failed_audit_write_still_answers_for_the_move(cleanup, monkeypatch):
    from backend.api.management import packet_cleanup

    def broken(*a, **k):
        raise RuntimeError("audit down")
    monkeypatch.setattr(packet_cleanup.audit, "record", broken)
    r = cleanup.client.delete(f"{BASE}/{cleanup.lid}/ib-game/held/{HELD}")
    assert r.status_code == 200, r.text
    assert not (cleanup.folder / "held" / HELD).exists()


def test_discard_is_for_immortal_barons_leagues_only(api):  # noqa: F811
    from backend.models.database import League
    client, db, _ = api
    bre = League(league_id="013", game_type="B", name="013B", is_active=True)
    db.add(bre)
    db.commit()
    assert client.delete(f"{BASE}/{bre.id}/ib-game/held/{HELD}").status_code == 404


# -- retention -----------------------------------------------------------------

def test_discarded_packets_expire_with_the_packet_retention_window(tmp_path):
    folder = tmp_path / "packets" / "discarded" / "902I"
    folder.mkdir(parents=True)
    old, new = folder / "old.brp", folder / "new.brp"
    old.write_bytes(b"x" * 10)
    new.write_bytes(b"y" * 5)
    past = time.time() - 20 * 86400
    os.utime(old, (past, past))
    cutoff = utcnow() - timedelta(days=14)

    assert discarded_packets.preview_discarded(tmp_path, cutoff) == (1, 10)
    assert discarded_packets.purge_discarded(tmp_path, cutoff) == (1, 10)
    assert not old.exists() and new.exists()
    # Packet retention off: nothing goes.
    assert discarded_packets.purge_discarded(tmp_path, None) == (0, 0)
    assert discarded_packets.purge_discarded(None, cutoff) == (0, 0)


def test_the_retention_pass_reports_discarded_packets(tmp_path):
    folder = tmp_path / "packets" / "discarded" / "902I"
    folder.mkdir(parents=True)
    f = folder / "old.brp"
    f.write_bytes(b"z" * 7)
    past = time.time() - 30 * 86400
    os.utime(f, (past, past))
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.models.database import Base
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    svc = RetentionService(db, retention_days=30, data_dir=str(tmp_path), packet_days=14)
    assert svc.preview()["discarded_files"] == 1
    result = svc.purge()
    assert (result["discarded_files"], result["discarded_bytes"]) == (1, 7)
    assert not f.exists()
    db.close()


def test_discard_held_resets_the_clock_retention_counts_from(tmp_path):
    held = tmp_path / "held"
    held.mkdir()
    f = held / HELD
    f.write_text("x")
    past = time.time() - 30 * 86400
    os.utime(f, (past, past))
    kept = discarded_packets.discard_held(held, tmp_path / "data", "902I", HELD)
    assert kept.stat().st_mtime > time.time() - 60


# -- review fixes (#420) -------------------------------------------------------

def test_retention_removes_only_discarded_packets_and_never_follows_a_link(tmp_path):
    """F1: a note in the folder, a folder not named for a league and a link to
    somewhere else are all left alone; twins of a packet name go."""
    root = tmp_path / "packets" / "discarded"
    league = root / "902I"
    league.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (root / "903I").symlink_to(elsewhere, target_is_directory=True)
    (root / "notes").mkdir()
    files = [league / HELD, league / (HELD + ".2"), league / "README.txt",
             elsewhere / "precious.brp", root / "notes" / "x.brp"]
    for f in files:
        f.write_text("x")
    (league / "link.brp").symlink_to(elsewhere / "precious.brp")
    past = time.time() - 30 * 86400
    for f in files:
        os.utime(f, (past, past))
    cutoff = utcnow() - timedelta(days=14)

    assert discarded_packets.purge_discarded(tmp_path, cutoff) == (2, 2)
    assert not (league / HELD).exists() and not (league / (HELD + ".2")).exists()
    assert (league / "README.txt").exists()
    assert (elsewhere / "precious.brp").exists() and (league / "link.brp").is_symlink()
    assert (root / "notes" / "x.brp").exists()


@pytest.mark.parametrize("fails", ["copyfile", "unlink"])
def test_a_discard_that_fails_partway_leaves_the_packet_held(tmp_path, monkeypatch, fails):
    """F2: the copy is made and timed before it is visible, and the original
    goes last: any failure leaves the packet where it was, and nothing half
    made behind."""
    import shutil
    held = tmp_path / "held"
    held.mkdir()
    (held / HELD).write_text("packet")
    if fails == "copyfile":
        monkeypatch.setattr(shutil, "copyfile", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    else:
        real = Path.unlink

        def unlink(self, *a, **k):
            if self.parent == held:
                raise OSError("read-only")
            return real(self, *a, **k)
        monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(OSError):
        discarded_packets.discard_held(held, tmp_path / "data", "902I", HELD)
    assert (held / HELD).read_text() == "packet"
    root = tmp_path / "data" / "packets" / "discarded"
    assert [p for p in root.rglob("*") if p.is_file()] == []


def test_a_discard_in_progress_is_never_in_the_retention_scan(tmp_path, monkeypatch):
    """F2: while the copy is being made, a purge finds nothing to delete."""
    import shutil
    held = tmp_path / "held"
    held.mkdir()
    (held / HELD).write_text("packet")
    past = time.time() - 30 * 86400
    os.utime(held / HELD, (past, past))
    data = tmp_path / "data"
    seen = []
    real = shutil.copyfile

    def copy(src, dst, *a, **k):
        out = real(src, dst, *a, **k)
        os.utime(dst, (past, past))        # as old as the original, mid-discard
        seen.append(discarded_packets.preview_discarded(data, utcnow() - timedelta(days=14)))
        return out
    monkeypatch.setattr(shutil, "copyfile", copy)
    kept = discarded_packets.discard_held(held, data, "902I", HELD)
    assert seen == [(0, 0)]
    assert kept.stat().st_mtime > time.time() - 60


def test_a_dismissed_refusal_no_longer_says_the_board_answered(hub):
    """F3: the refused packet carried the board's only recent TimeCheck. Once
    dismissed, it doesn't make the board look heard from."""
    db = hub["db"]
    db.query(Client).filter(Client.client_id == "board_A").one().bbs_name = "Board Alpha"
    db.commit()
    IB.generate_nodelist(db, hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    sent = utcnow().isoformat() + "Z"
    upload(hub, "A", name, body(2, "Board A", TimeChecks=[{"From": "Board A", "To": "Nova Hub",
                                                           "Sent": sent}]))
    _say(hub, 'A packet from node 2 named its board "Board A", but the roster calls\n'
              '  node 2 "Board Alpha", so it was refused. The two must match exactly.\n')
    run_batch(hub)
    s = hub["Session"]()
    pid = s.query(Packet).filter(Packet.filename == name.upper()).one().id
    s.close()
    assert _member_status(hub)["Board Alpha"]["game"]["heard"] is True

    hub["http"].post(f"/management/api/v1/leagues/{hub['league'].id}/ignored/dismiss",
                     json={"packet_ids": [pid]})
    alpha = _member_status(hub)["Board Alpha"]
    assert alpha["game"]["heard"] is False
    assert alpha["state"] == "game_silent"
