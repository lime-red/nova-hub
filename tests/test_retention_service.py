# tests/test_retention_service.py - retention_days, made to mean something (aaf4f89)
#
# `retention_days` was configured, documented and dead for the whole life of the
# project. These tests are the difference between a setting and a promise.

import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.core.clock import utcnow
from backend.models.database import (
    GameReset,
    League,
    Packet,
    ProcessingRun,
    ProcessingRunDay,
    ProcessingRunFile,
    ProcessingRunItem,
    ProcessingRunLeague,
)
from backend.services.retention_service import RetentionService


def _run(db, league, days_ago: int, log: str = "x" * 1000) -> ProcessingRun:
    run = ProcessingRun(
        league_id=league.id,
        started_at=utcnow() - timedelta(days=days_ago),
        status="completed",
        packets_processed=3,
        exit_code=0,
        dosemu_log=log,
        stdout_log="out",
        stderr_log="err",
    )
    db.add(run)
    db.commit()
    return run


def _file(db, run, league, days_ago: int, data: str = "y" * 500) -> ProcessingRunFile:
    f = ProcessingRunFile(
        processing_run_id=run.id,
        league_id=league.id,
        file_type="score",
        filename="BBSLAND.ANS",
        file_data=data,
        file_size=len(data),
        created_at=utcnow() - timedelta(days=days_ago),
    )
    db.add(f)
    db.commit()
    return f


class TestRetention:
    def test_aged_transcripts_are_dropped(self, db_session, sample_league):
        old = _run(db_session, sample_league, days_ago=60)
        service = RetentionService(db_session, retention_days=30)

        result = service.purge()

        db_session.refresh(old)
        assert old.dosemu_log is None
        assert old.stdout_log is None
        assert old.stderr_log is None
        assert result["rows"] == 3  # three columns on one row

    def test_recent_transcripts_are_kept(self, db_session, sample_league):
        fresh = _run(db_session, sample_league, days_ago=5)

        RetentionService(db_session, retention_days=30).purge()

        db_session.refresh(fresh)
        assert fresh.dosemu_log is not None

    def test_the_run_row_survives_its_transcript(self, db_session, sample_league):
        """The whole design of the card: history stays, bulk goes."""
        old = _run(db_session, sample_league, days_ago=60)
        run_id = old.id

        RetentionService(db_session, retention_days=30).purge()

        kept = db_session.get(ProcessingRun, run_id)
        assert kept is not None
        assert kept.status == "completed"
        assert kept.packets_processed == 3
        assert kept.exit_code == 0
        assert kept.league_id == sample_league.id

    def test_aged_generated_files_go_row_and_all(self, db_session, sample_league):
        """#223: a blanked file row said only a name and a size, and there were
        950 more a day. The body is dropped and then the row."""
        run = _run(db_session, sample_league, days_ago=60)
        old = _file(db_session, run, sample_league, days_ago=60).id
        fresh = _file(db_session, run, sample_league, days_ago=5).id

        result = RetentionService(db_session, retention_days=30).purge()

        assert db_session.get(ProcessingRunFile, old) is None
        assert db_session.get(ProcessingRunFile, fresh).file_data is not None
        assert result["file_rows"] == 1

    def test_zero_days_disables_the_pass(self, db_session, sample_league):
        """`retention_days = 0` means keep everything, and must be obeyed as
        literally as any other value -- a purge that ignored it would be the
        same class of bug as the one this card fixes."""
        ancient = _run(db_session, sample_league, days_ago=3650)

        service = RetentionService(db_session, retention_days=0)
        assert not service.enabled
        result = service.purge()

        db_session.refresh(ancient)
        assert ancient.dosemu_log is not None
        assert result["enabled"] is False

    def test_preview_changes_nothing(self, db_session, sample_league):
        old = _run(db_session, sample_league, days_ago=60)
        service = RetentionService(db_session, retention_days=30)

        result = service.preview()

        db_session.refresh(old)
        assert old.dosemu_log is not None, "--dry-run must not delete"
        assert result["rows"] == 3
        assert result["bytes"] >= 1000

    def test_preview_predicts_what_purge_does(self, db_session, sample_league):
        run = _run(db_session, sample_league, days_ago=60)
        _file(db_session, run, sample_league, days_ago=60)
        _run(db_session, sample_league, days_ago=1)
        service = RetentionService(db_session, retention_days=30)

        predicted = service.preview()
        actual = service.purge()

        assert predicted["rows"] == actual["rows"]
        assert predicted["bytes"] == actual["bytes"]

    def test_a_second_pass_is_a_no_op(self, db_session, sample_league):
        """Blanking rather than deleting makes the pass idempotent, which is
        what lets a purge be interrupted and simply resumed."""
        _run(db_session, sample_league, days_ago=60)
        service = RetentionService(db_session, retention_days=30)

        first = service.purge()
        second = service.purge()

        assert first["rows"] > 0
        assert second["rows"] == 0

    @pytest.mark.parametrize("batch_size", [1, 2, 500])
    def test_batching_does_not_change_the_result(
        self, db_session, sample_league, batch_size
    ):
        for _ in range(5):
            _run(db_session, sample_league, days_ago=60)

        result = RetentionService(
            db_session, retention_days=30, batch_size=batch_size
        ).purge()

        assert result["rows"] == 15
        assert db_session.query(ProcessingRun).filter(
            ProcessingRun.dosemu_log.isnot(None)
        ).count() == 0

    def test_a_run_with_no_transcript_is_not_counted(self, db_session, sample_league):
        """A failed run can have no log at all; it must not inflate the report."""
        _run(db_session, sample_league, days_ago=60, log=None)

        result = RetentionService(db_session, retention_days=30).purge()

        assert result["tiers"]["processing run transcripts"]["rows"] == 0


def _worked_on(db, run, *leagues):
    db.add_all(ProcessingRunLeague(processing_run_id=run.id, league_id=lg.id) for lg in leagues)
    db.commit()


def _day(db, league=None):
    q = db.query(ProcessingRunDay)
    q = q.filter(ProcessingRunDay.league_id.is_(None) if league is None
                 else ProcessingRunDay.league_id == league.id)
    return q.all()


class TestRunHistory:
    """#223: runs older than run_history_days are counted by day, then deleted."""

    def _other(self, db):
        other = League(league_id="556", game_type="B", name="Other", is_active=True)
        db.add(other)
        db.commit()
        return other

    def test_an_old_run_is_counted_by_day_for_the_hub_and_each_league(
        self, db_session, sample_league
    ):
        other = self._other(db_session)
        a = _run(db_session, sample_league, days_ago=120)
        a.league_id = None
        b = _run(db_session, sample_league, days_ago=120)
        b.league_id = None
        b.status, b.packets_unconsumed = "failed", 2
        db_session.commit()
        _worked_on(db_session, a, sample_league)
        _worked_on(db_session, b, sample_league, other)
        ids, day = [a.id, b.id], a.started_at.date()

        result = RetentionService(db_session, retention_days=30, run_days=90).purge()

        assert result["runs_rolled_up"] == 2
        assert db_session.query(ProcessingRun).filter(ProcessingRun.id.in_(ids)).count() == 0
        assert db_session.query(ProcessingRunLeague).count() == 0
        (hub,) = _day(db_session)
        assert (hub.runs, hub.completed, hub.failed, hub.problems) == (2, 1, 1, 1)
        assert (hub.packets_processed, hub.packets_unconsumed) == (6, 2)
        assert _day(db_session, sample_league)[0].runs == 2
        assert _day(db_session, other)[0].runs == 1
        assert hub.day == day

    def test_what_pointed_at_the_run_survives_it(self, db_session, sample_league):
        run = _run(db_session, sample_league, days_ago=120)
        item = ProcessingRunItem(processing_run_id=run.id, league_id=sample_league.id,
                                 direction="in", item_type="Recon")
        packet = Packet(filename="555B0201.001", league_id=sample_league.id,
                        source_bbs_index="02", dest_bbs_index="01", sequence_number=1,
                        file_size=1, processing_run_id=run.id)
        db_session.add_all([item, packet])
        db_session.commit()
        file_id = _file(db_session, run, sample_league, days_ago=5).id

        RetentionService(db_session, retention_days=30, run_days=90).purge()

        db_session.expire_all()
        assert db_session.get(ProcessingRunItem, item.id).processing_run_id is None
        assert db_session.get(Packet, packet.id).processing_run_id is None
        assert db_session.get(ProcessingRunFile, file_id) is None

    def test_recent_running_and_reset_runs_stay(self, db_session, sample_league):
        recent = _run(db_session, sample_league, days_ago=10)
        running = _run(db_session, sample_league, days_ago=120)
        running.status = "running"
        reset = _run(db_session, sample_league, days_ago=120)
        db_session.add(GameReset(league_id=sample_league.id, status="applied", settings={},
                                 processing_run_id=reset.id))
        db_session.commit()
        ids = {recent.id, running.id, reset.id}

        service = RetentionService(db_session, retention_days=30, run_days=90)
        assert service.preview()["runs_rolled_up"] == 0
        assert service.purge()["runs_rolled_up"] == 0
        assert {r.id for r in db_session.query(ProcessingRun)} == ids

    @pytest.mark.parametrize("batch_size", [1, 2, 500])
    def test_passes_and_batches_add_up_to_the_same_day(
        self, db_session, sample_league, batch_size
    ):
        for _ in range(3):
            _run(db_session, sample_league, days_ago=120)
        service = RetentionService(db_session, retention_days=30, run_days=90,
                                   batch_size=batch_size)
        assert service.purge()["runs_rolled_up"] == 3
        _run(db_session, sample_league, days_ago=120)
        assert service.purge()["runs_rolled_up"] == 1
        assert service.purge()["runs_rolled_up"] == 0
        (hub,) = _day(db_session)
        assert hub.runs == 4

    def test_zero_run_days_keeps_every_run(self, db_session, sample_league):
        _run(db_session, sample_league, days_ago=3650)
        RetentionService(db_session, retention_days=30, run_days=0).purge()
        assert db_session.query(ProcessingRun).count() == 1
