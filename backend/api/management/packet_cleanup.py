"""Clearing packets out of the admin's way (#417): dismiss what the hub's game
threw away from Member Status, and discard a held Immortal Barons packet.
See backend/services/discarded_packets.py."""
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.config import get_config
from backend.core.database import get_db
from backend.core.security import require_admin
from backend.logging_config import get_logger
from backend.models.database import League, Packet, SysopUser
from backend.services import audit, discarded_packets
from backend.services.ib_hub_game import HELD_DIR

logger = get_logger(context="packet_cleanup")

router = APIRouter()


class DismissRequest(BaseModel):
    packet_ids: List[int] = Field(..., min_length=1, max_length=500)


class DismissResponse(BaseModel):
    dismissed: int


class DiscardResponse(BaseModel):
    file: str
    kept_as: str


def _league(db: Session, league_id: int) -> League:
    league = db.get(League, league_id)
    if league is None:
        raise HTTPException(status_code=404, detail="League not found")
    return league


@router.post("/{league_id}/ignored/dismiss", response_model=DismissResponse,
             summary="Dismiss Packets the Hub's Game Threw Away")
async def dismiss_ignored(
    league_id: int,
    body: DismissRequest,
    request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Stop showing these packets on Member Status: ones the hub's game ignored
    as duplicates (BRE, FE) or refused (IB). The packet rows keep the mark and
    who dismissed it; nothing is deleted. Ids that aren't this league's marked
    packets, or are dismissed already, are left out of the count."""
    league = _league(db, league_id)
    rows = (db.query(Packet)
            .filter(Packet.league_id == league.id, Packet.id.in_(set(body.packet_ids)),
                    Packet.game_ignored_run_id != None,              # noqa: E711
                    Packet.game_ignore_dismissed_at == None)         # noqa: E711
            .order_by(Packet.id).all())
    now = utcnow()
    for p in rows:
        p.game_ignore_dismissed_at = now
        p.game_ignore_dismissed_by = current_user.username
    if rows:
        audit.record(db, "packet.ignore_dismissed", actor=current_user, target=league,
                     detail=", ".join(p.filename for p in rows), request=request)
    db.commit()
    return DismissResponse(dismissed=len(rows))


@router.delete("/{league_id}/ib-game/held/{name}", response_model=DiscardResponse,
               summary="Discard a Packet the Hub's Game Is Holding")
async def discard_held(
    league_id: int,
    name: str,
    request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Immortal Barons only: take a packet out of the hub game's `held/` folder
    (it will never be usable, as one caught in a protocol bump), which the
    game would otherwise drop after HeldPacketDays. It is moved to
    `packets/discarded/<league>/`, kept for `packet_retention_days`, and the
    audit log records it. 409 while a processing run or a league order is
    using the game: try again when it ends."""
    from backend.services.processing_service import _processing_lock
    from backend.services.providers import provider_for

    league = _league(db, league_id)
    if league.game_type != "I":
        raise HTTPException(status_code=404,
                            detail=f"League {league.full_id} is not an Immortal Barons league")
    if not discarded_packets.valid_held_name(name):
        raise HTTPException(status_code=400, detail="That is not the name of a held packet")
    config = get_config()._raw
    paths = provider_for("I")._paths(config, league)
    if paths is None:
        raise HTTPException(status_code=404, detail=f"The hub has no game for {league.full_id}")
    data_dir = Path(config.get("server", {}).get("data_dir", "./data"))
    # Plain strings for the log: after a failed audit commit, reading an
    # expired row would go back to the database (#420 F7).
    full_id, username = league.full_id, current_user.username
    if not _processing_lock.acquire(blocking=False):
        raise HTTPException(status_code=409,
                            detail="The hub's games are running; try again in a minute")
    try:
        kept = discarded_packets.discard_held(Path(paths[0]) / HELD_DIR, data_dir,
                                              league.full_id, name)
    except discarded_packets.NotDiscarded as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    except OSError as e:
        logger.error(f"Could not discard held packet {name} of {league.full_id}: {e}")
        raise HTTPException(status_code=500, detail="The hub could not move that packet")
    finally:
        from backend.services.game_reset.perform import _release_lock
        _release_lock()
    # The move is done and is what matters; a failed audit write must not
    # answer 500 for it (a retry would then find nothing to discard).
    try:
        audit.record(db, "packet.held_discarded", actor=current_user, target=league,
                     detail=f"{name} -> {kept}", request=request)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(f"Discarded {name} of {full_id} but could not audit it")
    logger.info(f"{username} discarded held packet {name} of {full_id}")
    return DiscardResponse(file=name, kept_as=str(kept))
