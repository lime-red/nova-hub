"""League memberships and the FTN addresses they use.

An FTN address belongs to a BBS and is unique across the hub; a membership
points at one of its own BBS's addresses. That is what stops one address
going to two BBSes in two leagues -- which happened in production while the
address was free text on each membership. Edits validate everything before
writing anything, so a rejected edit leaves the row untouched.
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import app, service_app, management_app
from backend.core.database import get_db
from backend.core.security import get_current_user
from backend.models.database import (
    ClientOwner,
    Base,
    Client,
    FtnAddress,
    League,
    LeagueMembership,
    SysopUser,
)

LEAGUES = "/management/api/v1/leagues"
CLIENTS = "/management/api/v1/clients"


def _admin():
    return SysopUser(id=1, username="admin", hashed_password="x", is_superuser=True)


def _sysop():
    return SysopUser(id=2, username="sysop", hashed_password="x", is_superuser=False)


@pytest.fixture
def api():
    import backend.core.database as _db_mod

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    saved_engine, saved_session = _db_mod.engine, _db_mod.SessionLocal
    _db_mod.engine, _db_mod.SessionLocal = engine, TestSession

    saved = {a: (a.dependency_overrides.get(get_db),
                 a.dependency_overrides.get(get_current_user))
             for a in (app, service_app, management_app)}
    for a in (app, service_app, management_app):
        a.dependency_overrides[get_db] = override_get_db
        a.dependency_overrides[get_current_user] = _admin

    db = TestSession()
    yield TestClient(app, base_url="https://testserver"), db
    db.close()

    for a, (old_db, old_user) in saved.items():
        a.dependency_overrides.pop(get_db, None)
        a.dependency_overrides.pop(get_current_user, None)
        if old_db:
            a.dependency_overrides[get_db] = old_db
        if old_user:
            a.dependency_overrides[get_current_user] = old_user
    _db_mod.engine, _db_mod.SessionLocal = saved_engine, saved_session


def _as_sysop():
    for a in (app, service_app, management_app):
        a.dependency_overrides[get_current_user] = _sysop


@pytest.fixture
def world(api):
    """League 900B: Alpha #2 at 135:135/20 (also holds unused /8), Beta #5 at /21.

    Returns a dict of ids.
    """
    _, db = api
    league = League(league_id="900", game_type="B", name="Test 900B", is_active=True)
    alpha = Client(client_id="alpha", client_secret="x", bbs_name="Alpha")
    beta = Client(client_id="beta", client_secret="x", bbs_name="Beta")
    db.add_all([league, alpha, beta])
    db.commit()
    a20 = FtnAddress(client_id=alpha.id, address="135:135/20")
    a8 = FtnAddress(client_id=alpha.id, address="135:135/8")
    b21 = FtnAddress(client_id=beta.id, address="135:135/21")
    db.add_all([a20, a8, b21])
    db.commit()
    ma = LeagueMembership(league_id=league.id, client_id=alpha.id, bbs_index=2,
                          ftn_address_id=a20.id, is_active=True)
    mb = LeagueMembership(league_id=league.id, client_id=beta.id, bbs_index=5,
                          ftn_address_id=b21.id, is_active=True)
    db.add_all([ma, mb])
    db.commit()
    return dict(league=league.id, alpha=alpha.id, beta=beta.id,
                a20=a20.id, a8=a8.id, b21=b21.id, ma=ma.id, mb=mb.id)


def _member(db, membership_id):
    db.expire_all()
    m = db.get(LeagueMembership, membership_id)
    return m.bbs_index, m.fidonet_address


# -- memberships ------------------------------------------------------------

def test_edit_index_and_address(api, world):
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 3, "ftn_address_id": world["a8"]})

    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["bbs_index"], body["fidonet_address"]) == (3, "135:135/8")
    assert [a["address"] for a in body["client_ftn_addresses"]] == ["135:135/20", "135:135/8"]
    assert _member(db, world["ma"]) == (3, "135:135/8")


def test_edit_one_field_leaves_the_other(api, world):
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"ftn_address_id": world["a8"]})

    assert r.status_code == 200, r.text
    assert _member(db, world["ma"]) == (2, "135:135/8")


def test_resaving_own_values_is_not_a_clash(api, world):
    client, _ = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 2, "ftn_address_id": world["a20"]})

    assert r.status_code == 200, r.text


def test_cannot_use_another_bbss_address(api, world):
    """The structural fix: Beta's address is not Alpha's to use."""
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"ftn_address_id": world["b21"]})

    assert r.status_code == 400
    assert r.json()["detail"] == "135:135/21 belongs to Beta, not Alpha"
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_index_clash_names_the_holder(api, world):
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 5})

    assert r.status_code == 400
    assert "BBS ID 5 is already assigned to Beta" in r.json()["detail"]
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_the_hubs_own_index_is_refused(api, world):
    # [hub] bbs_index is "01" in the test config; the nodelist would leave
    # a member on it out (#374).
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 1})

    assert r.status_code == 400
    assert "hub's own" in r.json()["detail"]
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_rejected_edit_writes_nothing(api, world):
    """A valid address with a clashing index must not half-apply."""
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 5, "ftn_address_id": world["a8"]})

    assert r.status_code == 400
    assert _member(db, world["ma"]) == (2, "135:135/20")


@pytest.mark.parametrize("payload", [{"bbs_index": 0}, {"bbs_index": 256},
                                     {"ftn_address_id": 9999}, {}])
def test_invalid_edit_is_refused(api, world, payload):
    client, db = api

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}", json=payload)

    assert r.status_code == 400
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_inactive_member_does_not_hold_its_index(api, world):
    client, db = api
    db.get(LeagueMembership, world["mb"]).is_active = False
    db.commit()

    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}", json={"bbs_index": 5})

    assert r.status_code == 200, r.text


def test_membership_must_belong_to_league(api, world):
    client, _ = api

    r = client.patch(f"{LEAGUES}/{world['league'] + 1}/members/{world['ma']}",
                     json={"bbs_index": 9})

    assert r.status_code == 404


def test_add_member_uses_one_of_its_own_addresses(api, world):
    client, db = api
    gamma = Client(client_id="gamma", client_secret="x", bbs_name="Gamma")
    db.add(gamma)
    db.commit()
    g30 = FtnAddress(client_id=gamma.id, address="135:135/30")
    db.add(g30)
    db.commit()

    refused = client.post(f"{LEAGUES}/{world['league']}/members",
                          json={"client_id": gamma.id, "bbs_index": 7, "ftn_address_id": world["a20"]})
    added = client.post(f"{LEAGUES}/{world['league']}/members",
                        json={"client_id": gamma.id, "bbs_index": 7, "ftn_address_id": g30.id})

    assert refused.status_code == 400
    assert "belongs to Alpha, not Gamma" in refused.json()["detail"]
    assert added.status_code == 200, added.text
    assert added.json()["fidonet_address"] == "135:135/30"


def test_league_detail_offers_each_clients_addresses(api, world):
    client, db = api
    gamma = Client(client_id="gamma", client_secret="x", bbs_name="Gamma", is_active=True)
    db.add(gamma)
    db.commit()
    db.add(FtnAddress(client_id=gamma.id, address="135:135/30"))
    db.commit()

    body = client.get(f"{LEAGUES}/{world['league']}").json()

    alpha = next(m for m in body["members"] if m["bbs_name"] == "Alpha")
    assert alpha["fidonet_address"] == "135:135/20"
    assert [a["address"] for a in alpha["client_ftn_addresses"]] == ["135:135/20", "135:135/8"]
    offered = next(c for c in body["available_clients"] if c["bbs_name"] == "Gamma")
    assert [a["address"] for a in offered["ftn_addresses"]] == ["135:135/30"]


# -- addresses on the BBS ---------------------------------------------------

def test_assign_address(api, world):
    client, _ = api

    r = client.post(f"{CLIENTS}/{world['beta']}/ftn-addresses", json={"address": " 13:10/105 "})

    assert r.status_code == 200, r.text
    assert r.json() == {"id": r.json()["id"], "address": "13:10/105", "leagues": []}


@pytest.mark.parametrize("address, detail", [
    ("135:135/20", "135:135/20 already belongs to Alpha"),
    ("135/20", "Invalid FTN address format"),
])
def test_assign_refuses_taken_or_malformed(api, world, address, detail):
    client, _ = api

    r = client.post(f"{CLIENTS}/{world['beta']}/ftn-addresses", json={"address": address})

    assert r.status_code == 400
    assert detail in r.json()["detail"]


def test_renumber_carries_its_memberships(api, world):
    client, db = api

    r = client.put(f"{CLIENTS}/{world['alpha']}/ftn-addresses/{world['a20']}",
                   json={"address": "135:135/22"})

    assert r.status_code == 200, r.text
    assert r.json()["leagues"] == ["900B"]
    assert _member(db, world["ma"]) == (2, "135:135/22")


def test_renumber_onto_a_taken_address_is_refused(api, world):
    client, db = api

    r = client.put(f"{CLIENTS}/{world['alpha']}/ftn-addresses/{world['a20']}",
                   json={"address": "135:135/21"})

    assert r.status_code == 400
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_address_in_use_cannot_be_removed(api, world):
    client, _ = api

    in_use = client.delete(f"{CLIENTS}/{world['alpha']}/ftn-addresses/{world['a20']}")
    unused = client.delete(f"{CLIENTS}/{world['alpha']}/ftn-addresses/{world['a8']}")

    assert in_use.status_code == 400
    assert "still used in 900B" in in_use.json()["detail"]
    assert unused.status_code == 200, unused.text


def test_address_must_be_this_clients(api, world):
    client, _ = api

    r = client.delete(f"{CLIENTS}/{world['beta']}/ftn-addresses/{world['a8']}")

    assert r.status_code == 404


def test_client_detail_lists_addresses_and_their_leagues(api, world):
    client, _ = api

    body = client.get(f"{CLIENTS}/{world['alpha']}").json()

    assert body["ftn_addresses"] == [
        {"id": world["a20"], "address": "135:135/20", "leagues": ["900B"]},
        {"id": world["a8"], "address": "135:135/8", "leagues": []},
    ]


# -- only admins assign -----------------------------------------------------

@pytest.mark.parametrize("method, path, payload", [
    ("patch", "LEAGUES/{league}/members/{ma}", {"bbs_index": 9}),
    ("post", "CLIENTS/{alpha}/ftn-addresses", {"address": "135:135/99"}),
    ("put", "CLIENTS/{alpha}/ftn-addresses/{a20}", {"address": "135:135/99"}),
    ("delete", "CLIENTS/{alpha}/ftn-addresses/{a8}", None),
])
def test_sysops_cannot_change_addresses(api, world, method, path, payload):
    """A sysop renumbering their own address would break every league using it."""
    client, db = api
    _as_sysop()
    url = path.replace("LEAGUES", LEAGUES).replace("CLIENTS", CLIENTS).format(**world)

    kwargs = {"json": payload} if payload is not None else {}
    r = getattr(client, method)(url, **kwargs)

    assert r.status_code == 403
    assert _member(db, world["ma"]) == (2, "135:135/20")


# -- the hub's own address --------------------------------------------------

def test_bbs_cannot_take_the_hubs_address(api, world):
    client, db = api
    league = db.get(League, world["league"])
    league.hub_fidonet_address = "135:1/1"
    db.commit()

    r = client.post(f"{CLIENTS}/{world['beta']}/ftn-addresses", json={"address": "135:1/1"})

    assert r.status_code == 400
    assert r.json()["detail"] == "135:1/1 is the hub's own address in 900B"


def test_hub_cannot_take_a_bbss_address(api, world):
    client, _ = api

    r = client.put(f"{LEAGUES}/{world['league']}", json={"hub_fidonet_address": "135:135/21"})

    assert r.status_code == 400
    assert "belongs to Beta" in r.json()["detail"]


# -- nodelist download ------------------------------------------------------

@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    import importlib

    # backend.core.config the attribute is the Config object, not the module
    config_mod = importlib.import_module("backend.core.config")

    monkeypatch.setattr(config_mod, "get_config",
                        lambda: {"server": {"data_dir": str(tmp_path)}})
    return tmp_path


def _write_nodelist(data_dir, name="BRNODES.900", body=b"1 HOST 2 5\r\n"):
    directory = data_dir / "nodelists" / "bre" / "900"
    directory.mkdir(parents=True)
    (directory / name).write_bytes(body)


def test_no_nodelist_yet(api, world, data_dir):
    client, _ = api

    assert client.get(f"{LEAGUES}/{world['league']}").json()["nodelist"] is None
    memberships = client.get(f"{CLIENTS}/{world['alpha']}").json()["league_memberships"]
    assert memberships[0]["nodelist_filename"] is None
    response = client.get(f"{LEAGUES}/{world['league']}/nodelist")
    assert response.status_code == 404
    assert "900B" in response.json()["detail"]


def test_league_and_client_pages_link_the_current_nodelist(api, world, data_dir):
    client, _ = api
    _write_nodelist(data_dir)

    info = client.get(f"{LEAGUES}/{world['league']}").json()["nodelist"]
    assert info["filename"] == "BRNODES.900"
    assert info["size"] == len(b"1 HOST 2 5\r\n")
    memberships = client.get(f"{CLIENTS}/{world['alpha']}").json()["league_memberships"]
    assert memberships[0]["nodelist_filename"] == "BRNODES.900"


def test_download_is_the_file_byte_for_byte(api, world, data_dir):
    client, _ = api
    _write_nodelist(data_dir, name="brnodes.900")  # hand-placed, lower case

    response = client.get(f"{LEAGUES}/{world['league']}/nodelist")

    assert response.status_code == 200
    assert response.content == b"1 HOST 2 5\r\n"  # CRLF untouched
    assert 'filename="brnodes.900"' in response.headers["content-disposition"]


def test_member_sysops_can_download_the_nodelist(api, world, data_dir):
    """The sysop of a member BBS can; any other sysop finds no such league."""
    client, db = api
    _write_nodelist(data_dir)
    _as_sysop()
    url = f"{LEAGUES}/{world['league']}/nodelist"

    assert client.get(url).status_code == 404

    db.add(SysopUser(id=2, username="sysop", hashed_password="x"))
    db.add(ClientOwner(sysop_user_id=2, client_id=world["alpha"]))
    db.commit()
    assert client.get(url).status_code == 200


def test_generated_nodelist_is_the_one_served(api, world, data_dir):
    client, db = api
    league = db.get(League, world["league"])
    league.hub_fidonet_address = "135:135/1"
    db.commit()

    assert client.post(f"{LEAGUES}/{world['league']}/generate-nodelist").status_code == 200
    body = client.get(f"{LEAGUES}/{world['league']}/nodelist").content

    assert b"135:135/20" in body and b"135:135/21" in body


def test_generating_an_unchanged_nodelist_says_so(api, world, data_dir):
    """The second press finds nothing to write, and says that rather than
    claiming to have written it: the file's time does not move."""
    client, db = api
    db.get(League, world["league"]).hub_fidonet_address = "135:135/1"
    db.commit()
    url = f"{LEAGUES}/{world['league']}/generate-nodelist"

    # Setting the address above went round the API, so nothing is there yet.
    assert client.post(url).json()["changed"] is True
    second = client.post(url).json()

    assert second["changed"] is False
    assert second["filename"] == "BRNODES.900" and second["members"] == 2



def _served_nodelist(client, world):
    response = client.get(f"{LEAGUES}/{world['league']}/nodelist")
    return response.content if response.status_code == 200 else None


def test_setting_the_hub_address_generates_the_nodelist(api, world, data_dir):
    """A league whose members were added before it had a hub address gets its
    nodelist when the address is set, without anyone asking for it."""
    client, _ = api
    assert _served_nodelist(client, world) is None

    response = client.put(f"{LEAGUES}/{world['league']}", json={"hub_fidonet_address": "135:135/1"})

    assert response.status_code == 200
    body = _served_nodelist(client, world)
    assert body is not None and b"135:135/1" in body and b"135:135/21" in body


def test_member_changes_regenerate_the_nodelist(api, world, data_dir):
    client, db = api
    db.get(League, world["league"]).hub_fidonet_address = "135:135/1"
    db.commit()
    gamma = Client(client_id="gamma", client_secret="x", bbs_name="Gamma")
    db.add(gamma)
    db.commit()
    g7 = FtnAddress(client_id=gamma.id, address="135:135/7")
    db.add(g7)
    db.commit()

    # Added: Gamma is in it.
    response = client.post(f"{LEAGUES}/{world['league']}/members",
                           json={"client_id": gamma.id, "bbs_index": 7, "ftn_address_id": g7.id})
    assert response.status_code == 200, response.text
    assert b"135:135/7" in _served_nodelist(client, world)

    # Edited: Alpha's new address replaces its old one.
    response = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                            json={"ftn_address_id": world["a8"]})
    assert response.status_code == 200, response.text
    body = _served_nodelist(client, world)
    assert b"135:135/8" in body and b"135:135/20" not in body

    # Removed: Gamma is gone again.
    assert client.delete(f"{LEAGUES}/{world['league']}/members/{gamma.id}").status_code == 200
    assert b"135:135/7" not in _served_nodelist(client, world)

# -- index pre-fill and the address book -------------------------------------

ADDRESS_BOOK = "/management/api/v1/address-book"


def _second_league(db, world, alpha_index):
    """901B, with Alpha at alpha_index and a new BBS Gamma (#7) not in 900B."""
    league = League(league_id="901", game_type="B", name="Test 901B", is_active=True)
    gamma = Client(client_id="gamma", client_secret="x", bbs_name="Gamma", is_active=True)
    db.add_all([league, gamma])
    db.commit()
    g = FtnAddress(client_id=gamma.id, address="135:135/7")
    db.add(g)
    db.commit()
    db.add_all([
        LeagueMembership(league_id=league.id, client_id=world["alpha"], bbs_index=alpha_index,
                         ftn_address_id=world["a8"], is_active=True),
        LeagueMembership(league_id=league.id, client_id=gamma.id, bbs_index=7,
                         ftn_address_id=g.id, is_active=True),
    ])
    db.commit()
    return league.id, gamma.id


def test_add_member_offers_the_index_a_bbs_holds_elsewhere(api, world):
    client, db = api
    _, gamma = _second_league(db, world, alpha_index=2)

    available = client.get(f"{LEAGUES}/{world['league']}").json()["available_clients"]

    offered = {c["id"]: c["other_leagues"] for c in available}
    assert offered[gamma] == [{"full_id": "901B", "bbs_index": 7}]


def test_address_book_lists_every_bbs_in_every_league(api, world):
    client, db = api
    league2, gamma = _second_league(db, world, alpha_index=2)

    book = client.get(ADDRESS_BOOK).json()

    assert [l["full_id"] for l in book["leagues"]] == ["900B", "901B"]
    rows = {b["bbs_name"]: b for b in book["bbses"]}
    assert set(rows) == {"Alpha", "Beta", "Gamma"}
    alpha = rows["Alpha"]
    assert alpha["addresses"] == ["135:135/20", "135:135/8"]
    assert {(m["league_id"], m["bbs_index"], m["fidonet_address"]) for m in alpha["memberships"]} == {
        (world["league"], 2, "135:135/20"),
        (league2, 2, "135:135/8"),
    }
    assert not any(b["index_differs"] for b in book["bbses"])


def test_address_book_flags_a_bbs_whose_index_differs(api, world):
    client, db = api
    _second_league(db, world, alpha_index=4)

    rows = {b["bbs_name"]: b for b in client.get(ADDRESS_BOOK).json()["bbses"]}

    assert rows["Alpha"]["index_differs"]
    assert not rows["Beta"]["index_differs"]


def test_address_book_ignores_inactive_memberships(api, world):
    client, db = api
    _second_league(db, world, alpha_index=4)
    db.query(LeagueMembership).filter(LeagueMembership.bbs_index == 4).update({"is_active": False})
    db.commit()

    rows = {b["bbs_name"]: b for b in client.get(ADDRESS_BOOK).json()["bbses"]}

    assert not rows["Alpha"]["index_differs"]
    assert len(rows["Alpha"]["memberships"]) == 1


def test_sysops_can_read_the_address_book(api, world):
    client, _ = api
    _as_sysop()

    assert client.get(ADDRESS_BOOK).status_code == 200


# -- league name and description --------------------------------------------

def test_admin_renames_a_league_and_it_is_audited(api, world):
    from backend.models.database import AuditEvent
    client, db = api

    r = client.put(f"{LEAGUES}/{world['league']}",
                   json={"name": "  Eclipse League ", "description": "Season 3"})

    assert r.status_code == 200
    assert (r.json()["name"], r.json()["description"]) == ("Eclipse League", "Season 3")
    event = db.query(AuditEvent).filter_by(action="league.updated").one()
    assert (event.target_type, event.target_id, event.target) == ("league", world["league"], "900B")
    assert event.detail == ("name: 'Test 900B' -> 'Eclipse League'; "
                            "description: None -> 'Season 3'")


def test_blank_name_is_refused_and_nothing_changes(api, world):
    client, db = api

    r = client.put(f"{LEAGUES}/{world['league']}", json={"name": "   ", "description": "x"})

    assert r.status_code == 422
    db.expire_all()
    league = db.get(League, world["league"])
    assert (league.name, league.description) == ("Test 900B", None)


def test_empty_description_clears_it(api, world):
    client, db = api
    client.put(f"{LEAGUES}/{world['league']}", json={"description": "Season 3"})

    r = client.put(f"{LEAGUES}/{world['league']}", json={"description": ""})

    assert r.status_code == 200
    assert r.json()["description"] is None


def test_saving_unchanged_values_writes_no_audit_event(api, world):
    from backend.models.database import AuditEvent
    client, db = api

    r = client.put(f"{LEAGUES}/{world['league']}", json={"name": "Test 900B"})

    assert r.status_code == 200
    assert db.query(AuditEvent).count() == 0


def test_sysop_cannot_rename_a_league(api, world):
    client, db = api
    _as_sysop()

    r = client.put(f"{LEAGUES}/{world['league']}", json={"name": "Mine now"})

    assert r.status_code == 403
    db.expire_all()
    assert db.get(League, world["league"]).name == "Test 900B"


# -- deleting a BBS ---------------------------------------------------------

def test_bbs_still_in_a_league_cannot_be_deleted(api, world):
    client, db = api

    r = client.delete(f"{CLIENTS}/{world['alpha']}")

    assert r.status_code == 409
    assert r.json()["detail"] == ("Alpha is still a member of 900B. "
                                  "Remove it from those leagues first.")
    db.expire_all()
    assert db.get(Client, world["alpha"]) is not None
    assert _member(db, world["ma"]) == (2, "135:135/20")


def test_bbs_removed_from_its_leagues_can_be_deleted(api, world):
    client, db = api
    assert client.delete(f"{LEAGUES}/{world['league']}/members/{world['alpha']}").status_code == 200

    r = client.delete(f"{CLIENTS}/{world['alpha']}")

    assert r.status_code == 200
    db.expire_all()
    assert db.get(Client, world["alpha"]) is None
    assert db.get(FtnAddress, world["a20"]) is None
    # The other member is untouched.
    assert _member(db, world["mb"]) == (5, "135:135/21")


# -- a board given up quarantines what waited there (#416 F7) -----------------

def _waiting_for(db, world, dest, owner, downloaded=False):
    from backend.core.clock import utcnow
    from backend.models.database import Packet
    p = Packet(filename=f"900B03{dest}.001", league_id=world["league"], source_bbs_index="03",
               dest_bbs_index=dest, dest_client_id=owner, sequence_number=1, file_size=1,
               checksum="c", processed_at=utcnow(),
               downloaded_at=utcnow() if downloaded else None)
    db.add(p)
    db.commit()
    return p.id


def _quarantined(db, pid):
    from backend.models.database import Packet
    db.expire_all()
    p = db.get(Packet, pid)
    return bool(p.has_error), p.error_message


def test_moving_a_member_quarantines_what_waited_at_its_old_index(api, world):
    client, db = api
    waiting = _waiting_for(db, world, "02", world["alpha"])
    taken = _waiting_for(db, world, "02", world["alpha"], downloaded=True)
    others = _waiting_for(db, world, "05", world["beta"])
    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}", json={"bbs_index": 3})
    assert r.status_code == 200, r.text
    is_q, why = _quarantined(db, waiting)
    assert is_q and "gave up the index" in why
    assert _quarantined(db, taken) == (False, None)
    assert _quarantined(db, others) == (False, None)


def test_an_edit_that_keeps_the_index_quarantines_nothing(api, world):
    client, db = api
    waiting = _waiting_for(db, world, "02", world["alpha"])
    r = client.patch(f"{LEAGUES}/{world['league']}/members/{world['ma']}",
                     json={"bbs_index": 2, "ftn_address_id": world["a8"]})
    assert r.status_code == 200, r.text
    assert _quarantined(db, waiting) == (False, None)


def test_removing_a_member_quarantines_what_waited_for_it(api, world):
    client, db = api
    waiting = _waiting_for(db, world, "05", world["beta"])
    r = client.delete(f"{LEAGUES}/{world['league']}/members/{world['beta']}")
    assert r.status_code == 200, r.text
    assert _quarantined(db, waiting)[0]
