"""A BRE/FE batch claims the uploads it hands its game (#406).

It moved nothing until after the game ran, then archived whatever hub
inbound held under each name: an upload arriving under the same name while
the game ran was archived as though processed, and its own row found no file.
"""
import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.models.database import Packet
from tests.test_immortal_barons import hub  # noqa: F401

NAME = "013B0201.001"


def _batch(tmp_path, monkeypatch, game_run):
    from backend.services.games import game_for_letter
    from backend.services.league_games import GameInstall
    from backend.services.processing_service import ProcessingService
    import backend.services.providers.sr_games as sr_games

    data = tmp_path / "data"
    for sub in ("packets/inbound", "packets/outbound", "packets/processed"):
        (data / sub).mkdir(parents=True)
    game = data / "dosemu" / "013" / "bre"
    install = GameInstall(league_db_id=1, full_id="013B", game=game_for_letter("B"),
                          folder=game, state="ready", enabled=True,
                          inbound=game / "inbound", outbound=game / "outbound",
                          timeout=60, dos_path="C:\\B013")
    monkeypatch.setattr(sr_games, "league_game", lambda config, league: install)
    (data / "packets" / "inbound" / NAME).write_bytes(b"first")
    packet = Packet(id=1, filename=NAME, league_id=1, source_bbs_index="02",
                    dest_bbs_index="01", sequence_number=1, file_size=5,
                    checksum=hashlib.sha256(b"first").hexdigest())
    league = MagicMock(id=1, league_id="013", game_type="B", full_id="013B")
    service = ProcessingService(MagicMock(), {"hub": {"bbs_index": "01"},
                                              "server": {"data_dir": str(data)}})
    service.dosemu_runner = MagicMock(run_game_process=game_run)
    service.ingest_processing_files = AsyncMock()
    service.collect_outbound_packets = AsyncMock()

    async def run():
        return await sr_games.SRGamesProvider().process_league(service, league, [packet], 77)
    run.service = service
    return data, run


def _inbound(data):
    return data / "packets" / "inbound"


@pytest.mark.asyncio
async def test_an_upload_arriving_while_the_game_runs_waits_for_the_next_batch(tmp_path, monkeypatch):
    data = None

    async def bre(install):
        for f in install.inbound.iterdir():
            f.unlink()
        (_inbound(data) / NAME).write_bytes(b"second")      # a retry lands meanwhile
        return {"status": "success", "output": ""}

    data, run = _batch(tmp_path, monkeypatch, bre)
    assert (await run())["status"] == "success"
    assert (data / "packets" / "processed" / NAME).read_bytes() == b"first"
    assert (_inbound(data) / NAME).read_bytes() == b"second"
    assert not (data / "packets" / "claimed" / "77").exists()


@pytest.mark.asyncio
async def test_a_failed_game_run_puts_its_uploads_back(tmp_path, monkeypatch):
    async def bre(install):
        return {"status": "error", "error": "dosemu died"}

    data, run = _batch(tmp_path, monkeypatch, bre)
    assert (await run())["status"] == "error"
    assert (_inbound(data) / NAME).read_bytes() == b"first"
    assert not (data / "packets" / "processed" / NAME).exists()
    assert not (data / "packets" / "claimed" / "77").exists()


@pytest.mark.asyncio
async def test_a_run_that_raises_puts_its_uploads_back(tmp_path, monkeypatch):
    async def bre(install):
        raise RuntimeError("boom")

    data, run = _batch(tmp_path, monkeypatch, bre)
    assert (await run())["status"] == "error"
    assert (_inbound(data) / NAME).read_bytes() == b"first"


@pytest.mark.asyncio
async def test_a_failed_run_whose_name_was_taken_meanwhile_keeps_both(tmp_path, monkeypatch):
    data = None

    async def bre(install):
        (_inbound(data) / NAME).write_bytes(b"second")
        return {"status": "error", "error": "dosemu died"}

    data, run = _batch(tmp_path, monkeypatch, bre)
    await run()
    assert (_inbound(data) / NAME).read_bytes() == b"second"
    assert (data / "packets" / "processed" / f"{NAME}.superseded-77").read_bytes() == b"first"


# -- review fixes (#416 F4-F6) -------------------------------------------------

@pytest.mark.asyncio
async def test_an_upload_that_replaced_the_batchs_file_is_not_taken_for_it(tmp_path, monkeypatch):
    """F5: an upload replaced the file after the batch was read, before this
    league ran. Those bytes are the next batch's; the row in this batch is
    marked, not routed, and its name's file goes back untouched."""
    async def bre(install):
        assert not any(install.inbound.iterdir()), "the game was handed the newer upload"
        return {"status": "success", "output": ""}

    data, run = _batch(tmp_path, monkeypatch, bre)
    (_inbound(data) / NAME).write_bytes(b"second")        # replaced before this league ran
    assert (await run())["status"] == "success"
    assert (_inbound(data) / NAME).read_bytes() == b"second"
    assert not (data / "packets" / "processed" / NAME).exists()
    assert not (data / "packets" / "claimed" / "77").exists()


@pytest.mark.asyncio
async def test_the_row_whose_file_was_replaced_says_so(tmp_path, monkeypatch):
    """F5: it is processed (no run waits on it for ever) and quarantined with
    the reason, so no board is offered bytes that aren't it."""
    import backend.services.providers.sr_games as sr_games
    captured = {}
    real = sr_games.SRGamesProvider.process_league

    async def spy(self, service, league, packets, run_id):
        captured["packets"] = packets
        return await real(self, service, league, packets, run_id)
    monkeypatch.setattr(sr_games.SRGamesProvider, "process_league", spy)

    async def bre(install):
        return {"status": "success", "output": ""}

    data, run = _batch(tmp_path, monkeypatch, bre)
    (_inbound(data) / NAME).write_bytes(b"second")
    await run()
    row, = captured["packets"]
    assert row.processed_at is not None and row.has_error is True
    assert "later upload" in row.error_message


def test_a_put_back_never_overwrites_an_upload_that_took_the_name(tmp_path, monkeypatch):
    """F6: an upload can publish the name between the check and the move;
    the put-back must not replace it."""
    import os
    from backend.services.providers.sr_games import SRGamesProvider
    inbound, processed, claim = (tmp_path / d for d in ("inbound", "processed", "claimed77"))
    for d in (inbound, processed, claim):
        d.mkdir()
    (claim / NAME).write_bytes(b"older")
    real_link = os.link

    def link(src, dst):
        (inbound / NAME).write_bytes(b"newer")     # the upload lands first
        return real_link(src, dst)
    monkeypatch.setattr(os, "link", link)
    SRGamesProvider._unclaim({NAME: claim / NAME}, claim, inbound, processed)
    assert (inbound / NAME).read_bytes() == b"newer"
    kept, = processed.iterdir()
    assert kept.read_bytes() == b"older" and "superseded" in kept.name


def test_claims_a_run_never_finished_are_put_back_at_startup(tmp_path):
    """F4: the hub stopped mid-run; its claimed files go back to inbound (or
    beside a newer upload), and the empty claim folders go."""
    from backend.services.providers.sr_games import SRGamesProvider
    packets = tmp_path / "packets"
    (packets / "claimed" / "77").mkdir(parents=True)
    (packets / "claimed" / "78").mkdir()
    (packets / "inbound").mkdir()
    (packets / "claimed" / "77" / NAME).write_bytes(b"stranded")
    (packets / "claimed" / "78" / "013B0301.001").write_bytes(b"old copy")
    (packets / "inbound" / "013B0301.001").write_bytes(b"newer upload")

    assert SRGamesProvider.recover_claims(tmp_path) == 2
    assert (packets / "inbound" / NAME).read_bytes() == b"stranded"
    assert (packets / "inbound" / "013B0301.001").read_bytes() == b"newer upload"
    assert [p.read_bytes() for p in (packets / "processed").iterdir()] == [b"old copy"]
    assert not any((packets / "claimed").iterdir())
    assert SRGamesProvider.recover_claims(tmp_path / "nowhere") == 0


def test_a_failed_upload_write_leaves_no_partial_file(hub, monkeypatch):
    """#416 F8: a failed rename (or a short write) must not leave the
    dot-named temporary file in inbound."""
    import os
    from tests.test_immortal_barons import ib_name, upload

    def broken(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        upload(hub, "A", ib_name(2, 1, 1), b"{}")
    inbound = hub["data"] / "packets" / "inbound"
    assert inbound.is_dir() and not [p for p in inbound.iterdir() if p.name.startswith(".")]


@pytest.mark.asyncio
async def test_a_commit_that_fails_leaves_the_claim_to_put_back(tmp_path, monkeypatch):
    """#416 F11: archiving copies; the claim goes only once the rows are
    committed. A failed commit (as a hub stopping there) puts it back."""
    async def bre(install):
        for f in install.inbound.iterdir():
            f.unlink()
        return {"status": "success", "output": ""}

    data, run = _batch(tmp_path, monkeypatch, bre)
    run.service.db.commit = MagicMock(side_effect=RuntimeError("database gone"))
    assert (await run())["status"] == "error"
    assert (_inbound(data) / NAME).read_bytes() == b"first"
    assert not (data / "packets" / "claimed" / "77").exists()


@pytest.mark.asyncio
async def test_a_claimed_file_that_vanishes_is_never_a_delivery(tmp_path, monkeypatch):
    """#416 F10: matched and claimed, then gone before archiving: the row is
    marked, not committed as delivered."""
    import backend.services.providers.sr_games as sr_games
    captured = {}
    real = sr_games.SRGamesProvider.process_league

    async def spy(self, service, league, packets, run_id):
        captured["packets"] = packets
        return await real(self, service, league, packets, run_id)
    monkeypatch.setattr(sr_games.SRGamesProvider, "process_league", spy)

    data = None

    async def bre(install):
        for f in install.inbound.iterdir():
            f.unlink()
        (data / "packets" / "claimed" / "77" / NAME).unlink()
        return {"status": "success", "output": ""}

    data, run = _batch(tmp_path, monkeypatch, bre)
    await run()
    row, = captured["packets"]
    assert row.has_error is True and "vanished" in row.error_message


def test_a_claim_whose_run_committed_it_is_removed_not_put_back(tmp_path):
    """#416 F11: the hub stopped between the commit and removing the claim;
    putting it back would have it read again."""
    from backend.services.providers.sr_games import SRGamesProvider
    packets = tmp_path / "packets"
    (packets / "claimed" / "77").mkdir(parents=True)
    (packets / "claimed" / "77" / NAME).write_bytes(b"done")
    (packets / "claimed" / "77" / "013B0301.001").write_bytes(b"pending")
    done = hashlib.sha256(b"done").hexdigest()
    SRGamesProvider.recover_claims(tmp_path, lambda name, digest: (name, digest) == (NAME, done))
    assert not (packets / "inbound" / NAME).exists()
    assert (packets / "inbound" / "013B0301.001").read_bytes() == b"pending"
    assert not (packets / "claimed" / "77").exists()

