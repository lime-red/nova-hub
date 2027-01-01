"""A delivery row is for the client that held its board when it was made
(#409), so a board index that changes hands doesn't hand over what was
queued for the last holder."""
import hashlib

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
