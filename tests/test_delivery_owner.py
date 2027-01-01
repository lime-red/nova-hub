"""A delivery row is for the client that held its board when it was made
(#409), so a board index that changes hands doesn't hand over what was
queued for the last holder."""
import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.clock import utcnow
from backend.core.security import get_password_hash
from backend.models.database import Client, LeagueMembership, Packet
from backend.services.league_utils import board_clients
from backend.services.providers.base import publish_nodelist
from tests.test_service_contract import PACKETS, SECRET, TOKEN_URL, _bearer, hub  # noqa: F401


MAIL_SUM = hashlib.sha256(b"private mail").hexdigest()


def _queued_for_board_02(db, league, data_dir, holder):
    (data_dir / "packets" / "outbound").mkdir(parents=True, exist_ok=True)
    (data_dir / "packets" / "outbound" / "555B0302.001").write_bytes(b"private mail")
    db.add(Packet(filename="555B0302.001", league_id=league.id, source_bbs_index="03",
                  dest_bbs_index="02", dest_client_id=holder.id, sequence_number=1,
                  file_size=12, checksum=MAIL_SUM, processed_at=utcnow()))
    db.commit()


def _hand_board_02_to_a_newcomer(client, db, league):
    old = db.query(Client).filter(Client.client_id == "board").one()
    db.query(LeagueMembership).filter(LeagueMembership.client_id == old.id).delete()
    new = Client(client_id="newcomer", client_secret=get_password_hash(SECRET),
                 bbs_name="The Newcomer")
    db.add(new)
    db.commit()
    db.add(LeagueMembership(client_id=new.id, league_id=league.id, bbs_index=2))
    db.commit()
    r = client.post(TOKEN_URL, data={"grant_type": "client_credentials",
                                       "client_id": "newcomer", "client_secret": SECRET})
    assert r.status_code == 200, r.text
    return old, new, {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_the_board_itself_lists_and_downloads_its_mail(hub):
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    headers = _bearer(client)
    assert [p["filename"] for p in client.get(PACKETS, headers=headers).json()["packets"]] \
        == ["555B0302.001"]
    assert client.get(f"{PACKETS}/555B0302.001", headers=headers).content == b"private mail"


def test_a_board_that_takes_an_index_does_not_get_the_last_holders_mail(hub):
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    _, _, newcomer = _hand_board_02_to_a_newcomer(client, db, league)
    assert client.get(PACKETS, headers=newcomer).json()["packets"] == []
    r = client.get(f"{PACKETS}/555B0302.001", headers=newcomer)
    assert r.status_code == 404 and r.content != b"private mail"


def test_a_row_from_before_owners_were_recorded_is_not_served(hub):
    """The migration fills in the rows it can; one it can't stays unserved."""
    client, db, league, data_dir = hub
    (data_dir / "packets" / "outbound").mkdir(parents=True, exist_ok=True)
    (data_dir / "packets" / "outbound" / "555B0302.001").write_bytes(b"private mail")
    db.add(Packet(filename="555B0302.001", league_id=league.id, source_bbs_index="03",
                  dest_bbs_index="02", sequence_number=1, file_size=12, processed_at=utcnow()))
    db.commit()
    headers = _bearer(client)
    assert client.get(PACKETS, headers=headers).json()["packets"] == []
    assert client.get(f"{PACKETS}/555B0302.001", headers=headers).status_code == 404


def test_a_nodelist_row_follows_its_board_to_the_new_holder(hub, tmp_path):
    client, db, league, data_dir = hub
    nodelist = tmp_path / "BRNODES.555"
    nodelist.write_bytes(b"nodes v1")
    publish_nodelist(db, data_dir, league, None, nodelist)
    db.commit()
    old, new, _ = _hand_board_02_to_a_newcomer(client, db, league)
    nodelist.write_bytes(b"nodes v2")
    publish_nodelist(db, data_dir, league, None, nodelist)
    db.commit()
    db.expire_all()
    row = db.query(Packet).filter(Packet.filename == "BRNODES.555").one()
    assert row.dest_client_id == new.id


def test_board_clients_are_the_active_members_with_an_index(hub):
    _, db, league, _ = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    idle = Client(client_id="idle", client_secret="x", bbs_name="Idle")
    unplaced = Client(client_id="unplaced", client_secret="x", bbs_name="Unplaced")
    db.add_all([idle, unplaced])
    db.commit()
    db.add_all([LeagueMembership(client_id=idle.id, league_id=league.id, bbs_index=16,
                                 is_active=False),
                LeagueMembership(client_id=unplaced.id, league_id=league.id, bbs_index=None)])
    db.commit()
    assert board_clients(db, league.id) == {"02": board.id}


def test_an_upload_records_who_its_board_is(hub, monkeypatch):
    """A packet routed on to board 03 is for 03's holder as it was then."""
    from backend.api.service import packets as packets_api

    class UploadConfig:
        class security:
            max_upload_size_bytes = 1 << 20

        def get(self, key, default=None):
            return {"data_dir": str(data_dir)} if key == "server" else default

    client, db, league, data_dir = hub
    monkeypatch.setattr(packets_api, "get_config", lambda: UploadConfig())
    third = Client(client_id="third", client_secret="x", bbs_name="Third")
    db.add(third)
    db.commit()
    db.add(LeagueMembership(client_id=third.id, league_id=league.id, bbs_index=3))
    db.commit()
    r = client.put(f"{PACKETS}/555B0203.001", content=b"for three",
                   headers={**_bearer(client), "Content-Type": "application/octet-stream"})
    assert r.status_code in (200, 201), r.text
    db.expire_all()
    row = db.query(Packet).filter(Packet.filename == "555B0203.001").one()
    assert row.dest_client_id == third.id
    assert (data_dir / "packets" / "inbound" / "555B0203.001").read_bytes() == b"for three"
    assert not list((data_dir / "packets" / "inbound").glob(".*.part"))


# -- review fixes (#416 F2, F7, F8) --------------------------------------------

def test_a_file_that_is_not_the_rows_bytes_is_never_served(hub):
    """F2: the name was reused for another packet; the row's own bytes are
    gone. Serving whatever holds the name would hand over someone else's."""
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    (data_dir / "packets" / "outbound" / "555B0302.001").write_bytes(b"someone else's")
    r = client.get(f"{PACKETS}/555B0302.001", headers=_bearer(client))
    assert r.status_code == 404 and b"someone" not in r.content
    db.expire_all()
    assert db.query(Packet).one().downloaded_at is None


def test_a_row_not_yet_processed_is_not_served(hub):
    """F2: before processing, the name in outbound may be an older packet's."""
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    db.query(Packet).one().processed_at = None
    db.commit()
    assert client.get(f"{PACKETS}/555B0302.001", headers=_bearer(client)).status_code == 404


def test_a_quarantined_row_is_neither_listed_nor_served_nor_counted(hub):
    """F7: the board's holder gave it up while it waited."""
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    row = db.query(Packet).one()
    row.has_error, row.error_message = True, "its board's holder gave up the index"
    db.commit()
    headers = _bearer(client)
    assert client.get(PACKETS, headers=headers).json()["packets"] == []
    assert client.get(f"{PACKETS}/555B0302.001", headers=headers).status_code == 404


def test_the_new_holders_queue_does_not_count_the_last_holders_mail(hub):
    """F7: Member Status counted by index alone, so the newcomer looked
    backlogged with mail it can never collect."""
    from backend.services import game_status
    client, db, league, data_dir = hub
    board = db.query(Client).filter(Client.client_id == "board").one()
    _queued_for_board_02(db, league, data_dir, board)
    _, new, _ = _hand_board_02_to_a_newcomer(client, db, league)
    m = db.query(LeagueMembership).filter(LeagueMembership.client_id == new.id).one()
    s = game_status.LeagueStatus(league=league, member=m, client=new)
    game_status._fill_queue(db, s, "02")
    assert s.waiting == 0



def test_a_nodelist_republished_for_the_new_holder_is_not_left_quarantined(hub, tmp_path):
    """#416 F9: the last holder left with its nodelist unread, so the row was
    quarantined; the fresh one published for the newcomer must be listed."""
    from backend.services.league_utils import quarantine_deliveries
    client, db, league, data_dir = hub
    nodelist = tmp_path / "BRNODES.555"
    nodelist.write_bytes(b"nodes v1")
    publish_nodelist(db, data_dir, league, None, nodelist)
    old = db.query(LeagueMembership).filter(LeagueMembership.bbs_index == 2).one()
    assert quarantine_deliveries(db, old) == 1
    db.commit()
    _, new, headers = _hand_board_02_to_a_newcomer(client, db, league)
    nodelist.write_bytes(b"nodes v2")
    publish_nodelist(db, data_dir, league, None, nodelist)
    db.expire_all()
    row = db.query(Packet).filter(Packet.filename == "BRNODES.555").one()
    assert row.dest_client_id == new.id and not row.has_error and row.error_message is None


def test_a_rewrite_of_mail_queued_for_a_boards_last_holder_is_quarantined(hub, monkeypatch):
    """#416 F13: board 02's game grows a pending packet for 03 under its name.
    03 changed hands meanwhile, so the rewrite (which carries the first
    version's records) is not the new holder's."""
    from backend.api.service import packets as packets_api
    from backend.services.league_utils import quarantine_deliveries

    class UploadConfig:
        class security:
            max_upload_size_bytes = 1 << 20

        def get(self, key, default=None):
            return {"data_dir": str(data_dir)} if key == "server" else default

    client, db, league, data_dir = hub
    monkeypatch.setattr(packets_api, "get_config", lambda: UploadConfig())
    first = Client(client_id="first", client_secret="x", bbs_name="First")
    second = Client(client_id="second", client_secret="x", bbs_name="Second")
    db.add_all([first, second])
    db.commit()
    db.add(LeagueMembership(client_id=first.id, league_id=league.id, bbs_index=3))
    db.commit()
    headers = {**_bearer(client), "Content-Type": "application/octet-stream"}
    r = client.put(f"{PACKETS}/555B0203.001", content=b"records for first", headers=headers)
    assert r.status_code in (200, 201), r.text
    leaving = db.query(LeagueMembership).filter(LeagueMembership.client_id == first.id).one()
    quarantine_deliveries(db, leaving)
    db.delete(leaving)
    db.commit()
    db.add(LeagueMembership(client_id=second.id, league_id=league.id, bbs_index=3))
    db.commit()
    r = client.put(f"{PACKETS}/555B0203.001", content=b"records for first, and more",
                   headers=headers)
    assert r.status_code in (200, 201), r.text
    db.expire_all()
    newest = db.query(Packet).filter(Packet.filename == "555B0203.001") \
        .order_by(Packet.id.desc()).first()
    assert newest.dest_client_id is None
    assert newest.has_error is True and "changed hands" in newest.error_message
    # and the rewrite after that is no more the new holder's than this one
    r = client.put(f"{PACKETS}/555B0203.001",
                   content=b"records for first, and more, and more", headers=headers)
    assert r.status_code in (200, 201), r.text
    db.expire_all()
    rows = db.query(Packet).filter(Packet.filename == "555B0203.001").all()
    assert len(rows) == 3
    assert all(p.has_error for p in rows)
    assert not any(p.dest_client_id == second.id for p in rows)


def test_a_rewrite_for_the_same_holder_is_not_quarantined(hub, monkeypatch):
    """#416 F13: the ordinary case, a packet grown before its board collects it."""
    from backend.api.service import packets as packets_api

    class UploadConfig:
        class security:
            max_upload_size_bytes = 1 << 20

        def get(self, key, default=None):
            return {"data_dir": str(data_dir)} if key == "server" else default

    client, db, league, data_dir = hub
    monkeypatch.setattr(packets_api, "get_config", lambda: UploadConfig())
    third = Client(client_id="third", client_secret="x", bbs_name="Third")
    db.add(third)
    db.commit()
    db.add(LeagueMembership(client_id=third.id, league_id=league.id, bbs_index=3))
    db.commit()
    headers = {**_bearer(client), "Content-Type": "application/octet-stream"}
    for body in (b"v1", b"v1 and v2"):
        r = client.put(f"{PACKETS}/555B0203.001", content=body, headers=headers)
        assert r.status_code in (200, 201), r.text
    db.expire_all()
    assert not any(p.has_error for p in db.query(Packet).all())


# -- second re-review (#416 F12, F14, F15): a real session ----------------------

def _real_batch(hub, monkeypatch, game_run, rows):
    """process_league on the hub fixture's own database, for rows already
    committed there whose files are in hub inbound."""
    from backend.services.games import game_for_letter
    from backend.services.league_games import GameInstall
    from backend.services.processing_service import ProcessingService
    import backend.services.providers.sr_games as sr_games

    _, db, league, data = hub
    for sub in ("packets/inbound", "packets/outbound", "packets/processed"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    game = data / "dosemu" / "555" / "bre"
    install = GameInstall(league_db_id=league.id, full_id="555B", game=game_for_letter("B"),
                          folder=game, state="ready", enabled=True,
                          inbound=game / "inbound", outbound=game / "outbound",
                          timeout=60, dos_path="C:\\B555")
    monkeypatch.setattr(sr_games, "league_game", lambda config, league: install)
    service = ProcessingService(db, {"hub": {"bbs_index": "01"},
                                     "server": {"data_dir": str(data)}})
    service.dosemu_runner = MagicMock(run_game_process=game_run)
    service.ingest_processing_files = AsyncMock()
    service.collect_outbound_packets = AsyncMock()

    async def run(run_id):
        return await sr_games.SRGamesProvider().process_league(service, league, rows(), run_id)
    return run


async def _eats(install):
    for f in install.inbound.iterdir():
        f.unlink()
    return {"status": "success", "output": ""}


def _direct(db, league, holder, body, **kw):
    row = Packet(filename="555B0203.001", league_id=league.id, source_bbs_index="02",
                 dest_bbs_index="03", dest_client_id=holder.id, sequence_number=1,
                 file_size=len(body), checksum=hashlib.sha256(body).hexdigest(), **kw)
    db.add(row)
    db.commit()
    return row


def _third(db, league):
    from backend.models.database import Client, LeagueMembership
    third = Client(client_id="third", client_secret="x", bbs_name="Third")
    db.add(third)
    db.commit()
    db.add(LeagueMembership(client_id=third.id, league_id=league.id, bbs_index=3))
    db.commit()
    return third


@pytest.mark.asyncio
async def test_a_newer_direct_version_retires_the_unread_older_one(hub, monkeypatch):
    """F14: two batches each publish a version to 03's one outbound file;
    the older unread row could never be served again and would sit in the
    listing for ever."""
    _, db, league, data = hub
    third = _third(db, league)
    inbound = data / "packets" / "inbound"
    inbound.mkdir(parents=True, exist_ok=True)
    first = _direct(db, league, third, b"version one")
    (inbound / first.filename).write_bytes(b"version one")
    assert (await _real_batch(hub, monkeypatch, _eats, lambda: [first])(1))["status"] == "success"
    second = _direct(db, league, third, b"version two")
    (inbound / second.filename).write_bytes(b"version two")
    assert (await _real_batch(hub, monkeypatch, _eats, lambda: [second])(2))["status"] == "success"
    db.expire_all()
    assert (data / "packets" / "outbound" / first.filename).read_bytes() == b"version two"
    assert db.get(Packet, first.id).has_error is True
    assert not db.get(Packet, second.id).has_error


@pytest.mark.asyncio
async def test_a_quarantined_direct_upload_is_not_put_in_outbound(hub, monkeypatch):
    """F13: a row quarantined at upload is archived, never published."""
    _, db, league, data = hub
    third = _third(db, league)
    inbound = data / "packets" / "inbound"
    inbound.mkdir(parents=True, exist_ok=True)
    row = _direct(db, league, third, b"grown", has_error=True,
                  error_message="rewritten after its board changed hands")
    (inbound / row.filename).write_bytes(b"grown")
    assert (await _real_batch(hub, monkeypatch, _eats, lambda: [row])(1))["status"] == "success"
    assert not (data / "packets" / "outbound" / row.filename).exists()
    assert (data / "packets" / "processed" / row.filename).read_bytes() == b"grown"


@pytest.mark.asyncio
async def test_a_failed_archive_copy_leaves_nothing_for_the_runs_commit(hub, monkeypatch):
    """F15: the copy to processed fails after the row was marked processed;
    the run's own status commit must not make that stick."""
    import backend.services.providers.sr_games as sr_games
    _, db, league, data = hub
    third = _third(db, league)
    inbound = data / "packets" / "inbound"
    inbound.mkdir(parents=True, exist_ok=True)
    row = _direct(db, league, third, b"mail")
    (inbound / row.filename).write_bytes(b"mail")
    real_copy = sr_games.shutil.copy2

    def full(src, dst, *a, **kw):
        if "processed" in str(dst):
            raise OSError("No space left on device")
        return real_copy(src, dst, *a, **kw)
    monkeypatch.setattr(sr_games.shutil, "copy2", full)
    result = await _real_batch(hub, monkeypatch, _eats, lambda: [row])(1)
    assert result["status"] == "error"
    db.commit()                    # as the run records its failure
    db.expire_all()
    assert db.get(Packet, row.id).processed_at is None
    assert (inbound / row.filename).read_bytes() == b"mail"


def test_a_pending_resend_keeps_its_claim_at_startup(hub):
    """F12: the same bytes were processed once before; this copy is a new,
    pending row's, so recovery puts it back rather than dropping it."""
    from backend.core.clock import utcnow
    from backend.services.providers.sr_games import SRGamesProvider
    _, db, league, data = hub
    third = _third(db, league)
    _direct(db, league, third, b"again", processed_at=utcnow())
    _direct(db, league, third, b"again")
    claim = data / "packets" / "claimed" / "9"
    claim.mkdir(parents=True)
    (claim / "555B0203.001").write_bytes(b"again")
    committed = SRGamesProvider.committed_in(db)
    SRGamesProvider.recover_claims(data, committed)
    assert (data / "packets" / "inbound" / "555B0203.001").read_bytes() == b"again"
    # and with only the processed row, the claim is archived already
    db.query(Packet).filter(Packet.processed_at.is_(None)).delete()
    db.commit()
    assert committed("555B0203.001", hashlib.sha256(b"again").hexdigest()) is True
