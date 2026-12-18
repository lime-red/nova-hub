"""The hub's timed recon request, for BRE and FE (#185).

A board's game sends a Recon Update when it has something to say, so a quiet
board can go a long time without one, and the hub's game (BBSINFO, the
turnaround chart's "cycle") can't tell a quiet board from a dead one. A
league with `recon_request` on has the hub's game ask every board, every
`recon_request_minutes` (default 360).

How the games do it, checked on copies of 015's BRE and FE games
(2026-12-11): `REQUEST` writes nothing itself. It queues a Recon Request,
with a Recon Update and Config Update, for every board, and the next
`PLANETARY` sends them. So a due league gets REQUEST then a PLANETARY of its
own, the way a game reset's first run is forced (`process_batch(also=...)`),
under the processing lock so no other run touches the game in between.

`recon_requested_at` moves on even when REQUEST fails, so a broken game is
retried one period later, not every minute. It is not moved when the lock
can't be had (a long reset holding it): the next check tries again.

An admin can also send one now from the league page (#265), with or without
the timer on. That request runs the same way but leaves `recon_requested_at`
alone, so the timer keeps its schedule.
"""
import asyncio
from datetime import datetime, timedelta
from typing import List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.logging_config import get_logger
from backend.models.database import League
from backend.services.games import game_for_letter
from backend.services.league_games import league_game

logger = get_logger(context="recon_request")

GAMES = ("B", "F")
DEFAULT_MINUTES = 360
# Each request is a game run for every board; more often than this is noise.
MIN_MINUTES = 30
MAX_MINUTES = 7 * 24 * 60
CHECK_EVERY_SECONDS = 60
# How long to wait for the processing lock before leaving it to the next check.
LOCK_WAIT = 10 * 60


def due(league: League, now: datetime) -> bool:
    """Whether the league's request is due: on, a BRE or FE league, and never
    sent or sent at least recon_request_minutes ago."""
    if not league.recon_request or league.game_type not in GAMES:
        return False
    last: Optional[datetime] = league.recon_requested_at
    every = timedelta(minutes=league.recon_request_minutes or DEFAULT_MINUTES)
    return last is None or now - last >= every


def due_leagues(db: Session, config: dict, now: datetime) -> List[League]:
    """The due leagues whose game can run now (a ready game, an enabled league)."""
    out = []
    for league in (db.query(League).filter(League.recon_request.is_(True))
                   .order_by(League.id)):
        if not due(league, now):
            continue
        install = league_game(config, league)
        if install is None or not install.runnable:
            continue
        out.append(league)
    return out


async def run_due(db: Session, config: dict) -> List[str]:
    """Send every due league its request. Returns the leagues asked, by full id."""
    from backend.services.game_reset.perform import _release_lock, _take_lock
    from backend.services.processing_service import ProcessingService

    if not due_leagues(db, config, utcnow()):
        return []
    if not await _take_lock(LOCK_WAIT):
        logger.warning(f"Recon request: the processing lock was busy for over "
                       f"{LOCK_WAIT // 60} minutes; trying again at the next check")
        return []
    asked: List[League] = []
    try:
        # Again under the lock: a run that held it may have been a reset.
        service = ProcessingService(db, config)
        for league in due_leagues(db, config, utcnow()):
            result = await service.dosemu_runner.run_request_command(league_game(config, league))
            league.recon_requested_at = utcnow()
            db.commit()
            if result.get("status") == "success":
                asked.append(league)
            else:
                logger.error(f"Recon request: {league.full_id} REQUEST failed, next try in "
                             f"{league.recon_request_minutes} min: "
                             f"{result.get('error') or result.get('status')}")
        if asked:
            run = await service.process_batch(
                also=tuple((game_for_letter(l.game_type).code, l.league_id) for l in asked))
            names = ", ".join(l.full_id for l in asked)
            if run is not None and run.status == "completed":
                logger.info(f"Recon request: sent for {names} (processing run {run.id})")
            else:
                logger.error(f"Recon request: queued for {names}, but the processing run "
                             f"after it did not complete"
                             + (f" (run {run.id}: {run.error_message})" if run else "")
                             + "; the next run that works sends it")
    finally:
        # Also starts any pass an upload queued meanwhile.
        _release_lock()
    return [l.full_id for l in asked]


# ── sent now, by hand (#265) ──────────────────────────────────────────────

_now_pending: Set[int] = set()   # league ids with a request-now queued or running
_now_jobs: Set[asyncio.Task] = set()


def cannot_send_now(config: dict, league: League) -> Optional[Tuple[int, str]]:
    """Why a request can't be sent for the league now, as (HTTP status, reason),
    or None."""
    if league.game_type not in GAMES:
        return 400, "A recon request is for BRE and FE leagues only"
    install = league_game(config, league)
    if install is None:
        return 404, f"The hub has no game for {league.full_id}"
    if not install.runnable:
        return 409, f"The hub's game for {league.full_id} is not ready to run, or the league is disabled"
    if league.id in _now_pending:
        return 409, f"A recon request for {league.full_id} is already on its way"
    return None


async def send_now(league_id: int, config: dict, lock_wait: float = LOCK_WAIT) -> bool:
    """The background job: send_one in its own session."""
    from backend.core.database import get_session
    db = get_session()
    try:
        league = db.get(League, league_id)
        return league is not None and await send_one(db, league, config, lock_wait)
    except Exception:
        logger.exception(f"Recon request now: league {league_id} failed unexpectedly")
        return False
    finally:
        _now_pending.discard(league_id)
        db.close()


async def send_one(db: Session, league: League, config: dict,
                   lock_wait: float = LOCK_WAIT) -> bool:
    """REQUEST then PLANETARY for one league, as the timer does, without moving
    the timer's clock. True when the request went out."""
    from backend.services.game_reset.perform import _release_lock, _take_lock
    from backend.services.processing_service import ProcessingService

    if not await _take_lock(lock_wait):
        logger.error(f"Recon request now: {league.full_id}: the processing lock was busy "
                     f"for over {lock_wait // 60:.0f} minutes; not sent")
        return False
    try:
        # Checked again under the lock: a reset may have run meanwhile.
        install = league_game(config, league)
        if install is None or not install.runnable:
            logger.error(f"Recon request now: {league.full_id}'s game can't run; not sent")
            return False
        service = ProcessingService(db, config)
        result = await service.dosemu_runner.run_request_command(install)
        if result.get("status") != "success":
            logger.error(f"Recon request now: {league.full_id} REQUEST failed: "
                         f"{result.get('error') or result.get('status')}")
            return False
        run = await service.process_batch(
            also=((game_for_letter(league.game_type).code, league.league_id),))
        if run is not None and run.status == "completed":
            logger.info(f"Recon request now: sent for {league.full_id} "
                        f"(processing run {run.id})")
        else:
            logger.error(f"Recon request now: queued for {league.full_id}, but the "
                         f"processing run after it did not complete"
                         + (f" (run {run.id}: {run.error_message})" if run else "")
                         + "; the next run that works sends it")
        return True
    finally:
        _release_lock()


def schedule_now(league: League, config: dict) -> asyncio.Task:
    """Start send_now in the background; the caller checked cannot_send_now."""
    _now_pending.add(league.id)
    task = asyncio.get_running_loop().create_task(send_now(league.id, config))
    _now_jobs.add(task)
    task.add_done_callback(_now_jobs.discard)
    return task
