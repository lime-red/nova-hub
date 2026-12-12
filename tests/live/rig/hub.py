"""The test hub: its config, its database, and a client that talks to it.

The hub is driven in-process rather than as a subprocess. Processing is an async
service call, not an HTTP endpoint, so a scenario needs to await it and then look
at the same database -- and an in-process TestClient gives both without the
polling and teardown races a real uvicorn would add.
"""
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from rig.layout import HUB_GAMES, HUB_INDEX, LEAGUES, NODES

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def hub_config(data_dir: Path, term: str = "linux") -> dict:
    """Config in the shape backend/ expects, pointed at the rig's installs.

    `term="dumb"` is the forced-failure lever: dosemu refuses to start and the
    run must be recorded as failed. Where each league's game is comes from the
    league_games rows seed() writes, in [games] root: the hub's installs
    (rig.layout, drive_c/leagues/B900). The commands, folders and completion
    marker are the games' own.
    """
    hub = NODES[HUB_INDEX]
    drive_c = hub.home / ".dosemu" / "drive_c"
    dosemu = {
        "dosemu_path": "/usr/bin/dosemu",
        "config_dir": str(data_dir / "dosemu_configs"),
        "capture_output": True,
        "timeout": 300,
        "term": term,
    }

    return {
        "server": {"host": "127.0.0.1", "port": 8900, "data_dir": str(data_dir)},
        "hub": {"bbs_name": hub.name, "bbs_index": f"{HUB_INDEX:02d}"},
        "processing": {"retention_days": 30},
        "dosemu": dosemu,
        "games": {"root": str(drive_c / HUB_GAMES), "drive_c": str(drive_c),
                  "images": str(data_dir / "images")},
        "database": {"path": str(data_dir / "nova-hub.db")},
        "security": {
            "jwt_secret": "rig-only-secret-not-used-anywhere-real-0123456789",
            "jwt_expiry_hours": 24,
            "max_upload_size_bytes": 10485760,
            "min_password_length": 12,
            "cookie_secure": False,
        },
        "rate_limiting": {"enabled": False},
        "alerting": {"enabled": False},
    }


def make_data_dir(root: Path) -> Path:
    """A fresh hub data dir: empty packet spool, empty dosemu log dir."""
    data = root / "nova-data"
    if data.exists():
        shutil.rmtree(data)
    for sub in ("packets/inbound", "packets/outbound", "packets/processed",
                "logs/dosemu", "dosemu_configs"):
        (data / sub).mkdir(parents=True)
    return data


class TestHub:
    """A hub instance with its own database, wired to the rig's game installs."""

    def __init__(self, data_dir: Path, config: dict):
        self.data_dir = Path(data_dir)
        self.config = config
        self._engine = None
        self._session = None

    # -- database ---------------------------------------------------------

    def start(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from backend.models.database import Base

        self._engine = create_engine(
            f"sqlite:///{self.data_dir / 'nova-hub.db'}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=self._engine)
        # Built from the models, so it is at head: say so, or a real server
        # started on it (rig/ib_league.py) refuses to (#247).
        from backend.core.schema_check import stamp_head
        stamp_head(self._engine)
        self._session = sessionmaker(bind=self._engine)()
        return self

    def stop(self):
        if self._session:
            self._session.close()
        if self._engine:
            self._engine.dispose()

    @property
    def db(self):
        return self._session

    # -- seeding ----------------------------------------------------------

    def _image(self, league):
        from backend.services.game_images import import_archive
        from rig import golden

        image, _ = import_archive(self.db, self.config, golden.archive(league.g), "rig")
        return image

    def seed(self, league_ids=None):
        """Register the leagues and their member clients.

        Returns {bbs_index: (client_id, client_secret)} for the non-hub nodes, so
        a scenario can authenticate as a real BBS.
        """
        from backend.models.database import League as LeagueRow, LeagueGame

        creds = {}
        for league_id in (league_ids or LEAGUES):
            league = LEAGUES[league_id]
            row = LeagueRow(
                league_id=league.number,
                game_type=league.game,
                name=f"Rig {league.league_id}",
                is_active=True,
            )
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            # The hub's own game: its install, by the folder name the hub uses,
            # and the golden image it was made from, so preflight holds its EXEs
            # and GAME/ to that image.
            self.db.add(LeagueGame(league_id=row.id, folder=league.hub_folder, state="ready",
                                   image_id=self._image(league).id))
            self.db.commit()
            creds.update(self.join(row, league))
        return creds

    def join(self, row, league):
        """Make the league's nodes, other than the hub, its members, as the
        member pages do: a client per node user, one membership each."""
        from backend.models.database import Client, FtnAddress, LeagueMembership

        creds = {}
        for index in league.members:
            if index == HUB_INDEX:
                continue
            node = NODES[index]
            client = (
                self.db.query(Client)
                .filter(Client.client_id == node.user)
                .first()
            )
            if client is None:
                client = Client(
                    client_id=node.user,
                    client_secret=f"{node.user}-secret",
                    bbs_name=node.name,
                    is_active=True,
                )
                self.db.add(client)
                self.db.commit()
                self.db.refresh(client)
            creds[index] = (client.client_id, f"{node.user}-secret")

            self.db.add(LeagueMembership(
                client_id=client.id,
                league_id=row.id,
                bbs_index=index,
                ftn_address=FtnAddress.get_or_create(self.db, client.id, league.fido_for(index)),
                is_active=True,
            ))
        self.db.commit()
        return creds

    # -- actions ----------------------------------------------------------

    async def process(self):
        """Run one processing batch, exactly as the scheduler would."""
        from backend.services.processing_service import ProcessingService

        service = ProcessingService(self.db, self.config)
        await service.process_batch()
        self.db.expire_all()
        return service

    def deliver(self, filename: str, payload: bytes):
        """Put a packet in the hub's inbound spool and register it.

        Bypasses HTTP on purpose: uploading is nova-client's job and is covered by
        the existing API tests. What the rig is here to exercise is what the hub
        does with a packet once it has one.
        """
        from backend.models.database import League as LeagueRow, Packet
        from backend.services.packet_service import parse_packet_filename

        info = parse_packet_filename(filename)
        assert info, f"{filename!r} is not a valid packet name"

        league_row = (
            self.db.query(LeagueRow)
            .filter(
                LeagueRow.league_id == info["league_id"],
                LeagueRow.game_type == info["game_type"],
            )
            .first()
        )
        assert league_row, f"league {info['league_id']}{info['game_type']} not seeded"

        (self.data_dir / "packets" / "inbound" / filename).write_bytes(payload)
        packet = Packet(
            filename=filename,
            league_id=league_row.id,
            source_bbs_index=info["source_bbs_index"],
            dest_bbs_index=info["dest_bbs_index"],
            sequence_number=info["sequence_number"],
            file_size=len(payload),
            file_data=None,
        )
        self.db.add(packet)
        self.db.commit()
        self.db.refresh(packet)
        return packet

    # -- inspection -------------------------------------------------------

    def runs(self):
        from backend.models.database import ProcessingRun
        return self.db.query(ProcessingRun).order_by(ProcessingRun.id).all()

    def last_run(self):
        runs = self.runs()
        return runs[-1] if runs else None

    def spool(self, which: str):
        d = self.data_dir / "packets" / which
        return sorted(p.name for p in d.glob("*")) if d.is_dir() else []

    def game_inbound(self, league_id: str):
        install = LEAGUES[league_id].install_path(NODES[HUB_INDEX])
        return sorted(p.name for p in (install / "INBOUND").glob("*"))

    def game_outbound(self, league_id: str):
        install = LEAGUES[league_id].install_path(NODES[HUB_INDEX])
        return sorted(p.name for p in (install / "OUTBOUND").glob("*"))

    def reconfigure(self, **config_kwargs):
        """Rebuild the config on the same data dir and database.

        Models an operator fixing config and restarting the service: the spool
        and the run history stay exactly as the previous run left them, which is
        the whole point when testing recovery.
        """
        self.config = hub_config(self.data_dir, **config_kwargs)
        return self

    def transcript(self, run=None):
        """The parsed dosemu transcript for a run."""
        from rig.transcript import Transcript

        run = run or self.last_run()
        return Transcript((run.dosemu_log or "").encode("utf-8", "replace"))


@contextmanager
def test_hub(root: Path, **config_kwargs):
    data_dir = make_data_dir(root)
    hub = TestHub(data_dir, hub_config(data_dir, **config_kwargs)).start()
    try:
        yield hub
    finally:
        hub.stop()
