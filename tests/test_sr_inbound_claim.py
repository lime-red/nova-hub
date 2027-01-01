"""A BRE/FE batch claims the uploads it hands its game (#406).

It moved nothing until after the game ran, then archived whatever hub
inbound held under each name: an upload arriving under the same name while
the game ran was archived as though processed, and its own row found no file.
"""
import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.models.database import Packet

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
