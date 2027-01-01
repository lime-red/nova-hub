"""The packets the hub's own Immortal Barons refused, and why (#407)."""
import json
from types import SimpleNamespace

from backend.core.clock import utcnow
from backend.models.database import Client, ClientLeaguePoll, Packet
from backend.services import game_refused
from tests.test_immortal_barons import IB, hub, ib_name, run_batch, upload  # noqa: F401

SAID = ('A packet from node 2 named its board "SJ eqx-hl #1", but the roster calls\n'
        '  node 2 "eqx-hl", so it was refused. The two must match exactly.\n')
OUTPUT = ("No packets applied from /x/inbound (skipped 1: 1 refused, not matching the sender's key)\n"
          + SAID + "Wrote 5 packets to /x/outbound\n"
          + "immortal-barons -maint: " + " ".join(SAID.split()) + "\n")
ROSTER = ("1\r\nNova Hub\r\n21:1/100\r\n-\r\n-\r\n-\r\n\r\n"
          "2\r\neqx-hl\r\n21:1/102\r\n-\r\n-\r\n-\r\n\r\n"
          "3\r\nBoard B\r\n21:1/103\r\n-\r\n-\r\n-\r\n\r\n")


def row(name, src="02"):
    return SimpleNamespace(filename=name, source_bbs_index=src)


def body(node, board, **extra):
    return json.dumps({"FromBoard": board, "ToBoard": "Nova Hub", "FromNode": node, "ToNode": 1,
                       "Seq": 7, "Scores": [{"Empire": "x"}] * 3, "Recon": None,
                       "IPMessages": [{"Body": "secret"}], **extra}).encode()


def test_ib_says_which_name_it_refused_and_only_that_boards_packets_are_marked():
    handed = [(row("L902-2-A-1.BRP"), body(2, "SJ eqx-hl #1")),
              (row("L902-3-B-1.BRP", "03"), body(3, "Board B"))]
    refused = game_refused.find(OUTPUT, handed, ROSTER)
    assert [r.packet.filename for r in refused] == ["L902-2-A-1.BRP"]
    assert refused[0].reason == ('A packet from node 2 named its board "SJ eqx-hl #1", but the '
                                 'roster calls node 2 "eqx-hl", so it was refused.')
    # What it held: sections and counts, never a message's text.
    assert refused[0].records == [{"type": "Scores", "count": 3}, {"type": "IPMessages", "count": 1}]
    assert "secret" not in json.dumps(refused[0].records)


def test_each_sentence_counts_once_though_ib_prints_it_twice():
    assert game_refused.refusals(OUTPUT) == {2: [
        'named its board "SJ eqx-hl #1", but the roster calls node 2 "eqx-hl"']}


def test_a_packet_under_another_name_from_the_same_node_is_not_the_one_refused():
    handed = [(row("L902-2-A-1.BRP"), body(2, "eqx-hl"))]
    assert game_refused.find(OUTPUT, handed, ROSTER) == []


def test_with_no_sentence_a_name_the_roster_does_not_know_is_still_refused():
    """IB may say it once; the rule it states holds on every run."""
    handed = [(row("L902-2-A-1.BRP"), body(2, "SJ eqx-hl #1")),
              (row("L902-3-B-1.BRP", "03"), body(3, "Board B"))]
    refused = game_refused.find("Wrote 1 packets\n", handed, ROSTER)
    assert [r.packet.filename for r in refused] == ["L902-2-A-1.BRP"]
    assert 'roster calls node 2 "eqx-hl"' in refused[0].reason


def test_whitespace_alone_never_marks_a_packet():
    handed = [(row("L902-3-B-1.BRP", "03"), body(3, " Board  B "))]
    assert game_refused.find("", handed, ROSTER) == []


def test_no_roster_and_no_sentence_marks_nothing():
    assert game_refused.find("", [(row("L902-2-A-1.BRP"), body(2, "anything"))], None) == []


def test_another_refusal_marks_the_nodes_packet_only_when_it_sent_one():
    said = "A packet from node 3 was signed with a key the roster doesn't hold, so it was refused.\n"
    one = [(row("L902-3-B-1.BRP", "03"), body(3, "Board B"))]
    refused = game_refused.find(said, one, ROSTER, complete=True)
    assert [r.packet.filename for r in refused] == ["L902-3-B-1.BRP"]
    assert refused[0].reason == ("A packet from node 3 was signed with a key the roster doesn't "
                                 "hold, so it was refused.")
    two = one + [(row("L902-3-C-1.BRP", "03"), body(3, "Board B"))]
    assert game_refused.find(said, two, ROSTER, complete=True) == []
    # F3: a file left in the inbound from an earlier run may be the one meant.
    assert game_refused.find(said, one, ROSTER, complete=False) == []
    junk = (row("L902-3-J-1.BRP", "03"), b"\x00junk")
    assert game_refused.find(said, one + [junk], ROSTER, complete=True) == []


def test_a_packet_that_is_not_json_is_never_marked():
    assert game_refused.find(OUTPUT, [(row("L902-2-A-1.BRP"), b"\x00junk")], ROSTER) == []


def test_the_roster_reads_the_relay_hub_and_every_board():
    assert game_refused.roster_names("1 RELAY\r\nHub\r\na\r\nb\r\nc\r\nd\r\n\r\n"
                                     "2\r\nBoard A\r\na\r\nb\r\nc\r\nd\r\nkey\r\n\r\n") == {
        1: "Hub", 2: "Board A"}


# -- end to end ----------------------------------------------------------------

def _say(hub, text):
    """The fake game prints `text` and exits 1, as IB does for a new fault."""
    script, = (hub["data"] / "images").glob("*/immortal-barons")
    script.write_text(script.read_text().replace(
        'echo "planetary run done"', 'echo "planetary run done"\n[ -f "$DATA/say" ] && cat "$DATA/say"'))
    (hub["game"] / "say").write_text(text)
    (hub["game"] / "exit_code").write_text("1")


def _member_status(hub):
    league = hub["league"]
    db = hub["Session"]()
    if db.get(ClientLeaguePoll, (hub["boards"]["A"].id, league.id)) is None:
        db.add(ClientLeaguePoll(client_id=hub["boards"]["A"].id, league_id=league.id,
                                first_poll_at=utcnow(), last_poll_at=utcnow()))
        db.commit()
    db.close()
    rows = hub["http"].get(f"/management/api/v1/leagues/{league.id}/member-status").json()["rows"]
    return {r["bbs_name"]: r for r in rows}


def test_a_refused_packet_shows_on_member_status_with_its_reason(hub):
    db = hub["db"]
    db.query(Client).filter(Client.client_id == "board_A").one().bbs_name = "Board Alpha"
    db.commit()
    IB.generate_nodelist(db, hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    _say(hub, 'A packet from node 2 named its board "Board A", but the roster calls\n'
              '  node 2 "Board Alpha", so it was refused. The two must match exactly.\n')

    status, error = run_batch(hub)
    assert status == "failed" and "exited 1" in error

    s = hub["Session"]()
    p = s.query(Packet).filter(Packet.filename == name.upper()).one()
    assert p.game_ignored_run_id is not None and p.game_duplicate_of is None
    assert 'roster calls node 2 "Board Alpha"' in p.game_ignored_reason
    s.close()

    alpha = _member_status(hub)["Board Alpha"]
    assert alpha["state"] == "packet_refused"
    assert alpha["state_label"] == "Hub game refused a packet from it"
    assert alpha["state_detail"].startswith(f"{name.upper()} was refused ")
    assert 'named its board "Board A"' in alpha["state_detail"]
    ignored, = alpha["game"]["ignored"]
    assert ignored["reason"].startswith("A packet from node 2 named its board")
    assert {"type": "Scores", "count": 3, "src": None, "dst": None, "size": None} in ignored["records"]


def test_a_packet_the_game_took_is_not_marked(hub):
    IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    assert run_batch(hub)[0] == "completed"
    s = hub["Session"]()
    assert s.query(Packet).filter(Packet.filename == name.upper()).one().game_ignored_run_id is None
    s.close()
    assert _member_status(hub)["Board A"]["state"] != "packet_refused"


def test_a_long_name_is_compared_whole():
    """F4: the display helper cuts names at 64 characters."""
    name = "N" * 65
    roster = ROSTER.replace("eqx-hl", name)
    assert game_refused.find("", [(row("L902-2-A-1.BRP"), body(2, name))], roster) == []
    refused = game_refused.find("", [(row("L902-2-A-1.BRP"), body(2, name + "x"))], roster)
    assert f'"{name}x"' in refused[0].reason


def test_a_name_sqlite_cannot_store_is_escaped_not_fatal():
    """F5: JSON lets a packet carry an unpaired surrogate."""
    data = b'{"FromBoard": "Bad \\ud800 Board", "FromNode": 2, "\\udc00x": [1]}'
    refused = game_refused.find("", [(row("L902-2-A-1.BRP"), data)], ROSTER)
    refused[0].reason.encode("utf-8")
    json.dumps(refused[0].records).encode("utf-8")
    assert "\\ud800" in refused[0].reason


def _keep(hub):
    """The fake game exits before it reads its inbound, as a game that fails to start."""
    script, = (hub["data"] / "images").glob("*/immortal-barons")
    script.write_text(script.read_text().replace('DATA="$3"\n', 'DATA="$3"\n[ -f "$DATA/keep" ] && exit 1\n'))
    (hub["game"] / "keep").write_text("")


def test_a_packet_the_game_never_read_is_not_refused(hub):
    """F2: the roster says the name is wrong, but the file is still waiting."""
    db = hub["db"]
    db.query(Client).filter(Client.client_id == "board_A").one().bbs_name = "Board Alpha"
    db.commit()
    IB.generate_nodelist(db, hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    _keep(hub)
    assert run_batch(hub)[0] == "failed"
    assert (hub["game"] / "inbound" / name.upper()).exists() or (hub["game"] / "inbound" / name).exists()
    s = hub["Session"]()
    assert s.query(Packet).filter(Packet.filename == name.upper()).one().game_ignored_run_id is None
    s.close()


def test_the_detail_says_when_it_began_and_what_to_change():
    """F6."""
    import datetime as dt
    from backend.services.game_status import GameView, IgnoredPacket, refused_detail
    why = ('A packet from node 2 named its board "A", but the roster calls node 2 "B", '
           'so it was refused.')
    t0 = dt.datetime(2027, 1, 1, 10, 0)
    g = GameView(source="timecheck", ignored=[
        IgnoredPacket("L2.BRP", None, t0 + dt.timedelta(days=2), 3, None, [], why),
        IgnoredPacket("L1.BRP", None, t0, 1, None, [], why)])
    text = refused_detail(g)
    assert "First refused for this 2027-01-01 10:00 UTC" in text
    assert "change the name there, or change it back in the hub" in text


def test_ibs_own_sentence_marks_a_refusal_the_roster_cannot_see(hub):
    """The name matches; IB refuses the packet for its key, and says so."""
    IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    _say(hub, "A packet from node 2 was signed with a key the roster doesn't hold,\n"
              "  so it was refused.\n")
    assert run_batch(hub)[0] == "failed"
    s = hub["Session"]()
    p = s.query(Packet).filter(Packet.filename == name.upper()).one()
    assert p.game_ignored_reason == ("A packet from node 2 was signed with a key the roster "
                                     "doesn't hold, so it was refused.")
    s.close()
    assert _member_status(hub)["Board A"]["state"] == "packet_refused"


def test_a_file_left_from_an_earlier_run_keeps_a_nameless_refusal_off_the_new_one(hub):
    """F3: IB may have meant the old file, which the hub didn't hand it this run."""
    IB.generate_nodelist(hub["db"], hub["config"], hub["league"])
    (hub["game"] / "inbound" / ib_name(2, 9, 1).upper()).write_bytes(body(2, "Board A"))
    name = ib_name(2, 1, 1)
    upload(hub, "A", name, body(2, "Board A"))
    _say(hub, "A packet from node 2 was signed with a key the roster doesn't hold,\n"
              "  so it was refused.\n")
    run_batch(hub)
    s = hub["Session"]()
    assert s.query(Packet).filter(Packet.filename == name.upper()).one().game_ignored_run_id is None
    s.close()


def test_a_name_refused_for_its_spaces_is_told_from_the_one_accepted():
    """F7: IB refused "Board  A" (two spaces); "Board A" matched the roster."""
    said = ('A packet from node 2 named its board "Board  A", but the roster calls\n'
            '  node 2 "Board A", so it was refused. The two must match exactly.\n')
    roster = ROSTER.replace("eqx-hl", "Board A")
    handed = [(row("L902-2-A-1.BRP"), body(2, "Board  A")),
              (row("L902-2-B-1.BRP"), body(2, "Board A"))]
    refused = game_refused.find(said, handed, roster)
    assert [r.packet.filename for r in refused] == ["L902-2-A-1.BRP"]
