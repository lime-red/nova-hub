"""Where each BRE attack got to: the journey behind a Missing In Transit.

See backend/services/attack_trace.py for how a journey is assembled, and
backend/services/bre_packet.py for how an attack is read out of a packet.
"""
from datetime import datetime, timedelta
from typing import List, Optional

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.config import get_config
from backend.services.providers.base import hub_hex
from backend.core.database import get_db
from backend.core.security import require_admin
from backend.logging_config import get_logger
from backend.models.database import League, SysopUser
from backend.schemas.attacks import AttackForces, AttackHop, AttackJourney
from backend.services import attack_trace, bre_packet, fe_packet, ib_packet

router = APIRouter()
logger = get_logger(context="management_attacks")

DEFAULT_WINDOW_DAYS = 14
MAX_WINDOW_DAYS = 365
# BRE: 16 hex digits. IB: game.origin.number (ib_packet.action_id).
# BRE: 16 hex; FE: 20 hex; IB: game.board.number
ATTACK_ID = r"^([0-9a-fA-F]{16}|[0-9a-fA-F]{20}|[0-9]{1,6}\.[0-9]{1,3}\.[0-9]{1,12})$"
STAGES = ("result delivered", "result awaiting pickup", "awaiting result",
          "attack awaiting pickup")


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.isoformat() if t else None


def _ib_held(db: Session) -> dict:
    """league id -> the boards each hub IB game holds for their protocol."""
    from backend.services import game_status
    config = get_config()._raw
    hub = game_status._hex(game_status.hub_index_from(config))
    data_dir = Path(config.get("server", {}).get("data_dir", "./data"))
    leagues = db.query(League).filter(League.game_type == "I").all()
    return {lid: {b.index for b in game.boards.values() if b.protocol_held and b.index}
            for lid, game in game_status.hub_games(db, leagues, hub, data_dir, config).items()}


@router.get("/", response_model=List[AttackJourney], summary="List Attack Journeys")
async def list_attacks(
    days: int = Query(DEFAULT_WINDOW_DAYS, ge=1, le=MAX_WINDOW_DAYS),
    league_id: Optional[int] = Query(None),
    planet: Optional[int] = Query(None, description="Attacker's or target's planet"),
    attack_id: Optional[str] = Query(None, pattern=r"^[0-9a-fA-F.]{1,40}$",
                                     description="ID or a prefix of it; ignores `days`"),
    stage: Optional[str] = Query(None),
    mit: Optional[str] = Query(None, pattern="^(late|possible|overdue|any)$"),
    limit: int = Query(500, ge=1, le=2000),
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Individual attacks, most recently launched first, each with its hops.

    **Query Parameters:**
    - `days`: launched within this many days (default 14)
    - `league_id`, `planet`: filters; `planet` matches either side
    - `attack_id`: find one attack by ID, whatever its age
    - `stage`: only attacks whose journey stopped at this stage
    - `mit`: `late` (result handed over after the attacker's board rolled into the
      due date, so discarded), `possible` (handed over while it rolled over, or no
      rollover seen yet), `overdue` (past the due date, no result delivered), or `any`
    """
    hub_index = hub_hex(get_config())  # as packet rows store it (#378)
    since = None if attack_id else utcnow() - timedelta(days=days)
    found = attack_trace.journeys(db, hub_index, league_id=league_id, since=since,
                                  planet=planet, attack_id=attack_id, limit=2000,
                                  held=_ib_held(db))
    if stage:
        found = [j for j in found if j.stage == stage]
    if mit:
        found = [j for j in found if j.mit and (mit == "any" or j.mit == mit)]

    names = {lg.id: lg.name for lg in db.query(League).all()}
    return [
        AttackJourney(
            attack_id=j.attack_id,
            league_id=j.league_id,
            league_name=names.get(j.league_id),
            from_planet=j.from_planet,
            to_planet=j.to_planet,
            attacker=j.attacker,
            target=j.target,
            attacker_name=j.attacker_name,
            target_name=j.target_name,
            attack_type=j.attack_type,
            launched=_iso(j.launched),
            resolved=_iso(j.resolved),
            attack_at_hub=_iso(j.attack_at_hub),
            attack_delivered=_iso(j.attack_delivered),
            result_at_hub=_iso(j.result_at_hub),
            result_delivered=_iso(j.result_delivered),
            stage=j.stage,
            lost_attack_days=j.lost_attack_days,
            mit_due_local=_iso(j.mit_due_local),
            mit_due=_iso(j.mit_due),
            attacker_clock_minutes=(None if j.attacker_clock is None
                                    else int(j.attacker_clock.total_seconds() // 60)),
            rollover_after=_iso(j.rollover[0]) if j.rollover else None,
            rollover_before=_iso(j.rollover[1]) if j.rollover else None,
            unheld_relay_to=j.unheld_relay_to,
            mit=j.mit,
            paused=j.paused,
            days_left=j.days_left,
            hops=[AttackHop(is_result=h.is_result, packet_id=h.packet_id,
                            filename=h.filename, source_bbs=h.source_bbs,
                            dest_bbs=h.dest_bbs, at_hub=_iso(h.at_hub),
                            taken=_iso(h.taken), ignored=h.ignored) for h in j.hops],
        )
        for j in found[:limit]
    ]


@router.get("/{attack_id}/forces", response_model=AttackForces,
            summary="Reveal an Attack's Forces (admin)")
async def reveal_forces(
    attack_id: str = PathParam(..., pattern=ATTACK_ID),
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Forces sent, and once resolved, whether it won, the losses, and regions taken.

    Hidden game state, so admin only, one attack per request, and never part of
    the listing: the UI fetches it only when the admin clicks to reveal. Each
    reveal is logged.
    """
    data_dir = Path(get_config().get("server", {}).get("data_dir", "./data"))
    try:
        f = attack_trace.forces(db, attack_id, data_dir)
    except bre_packet.PacketFormatError as exc:
        raise HTTPException(status_code=422, detail=f"The stored attack can't be read: {exc}")
    if f is None:
        raise HTTPException(status_code=404, detail="No stored packet holds this attack")
    logger.info(f"Attack {attack_id.lower()} forces revealed to {current_user.username}")
    if isinstance(f, fe_packet.Forces):
        resolved = f.success is not None
        return AttackForces(
            attack_id=attack_id.lower(), sent=f.sent, resolved=resolved,
            success=f.success, lost=f.lost,
            returned=None if f.lost is None else
            {u: max(0, n - f.lost.get(u, 0)) for u, n in f.sent.items()},
            regions_captured=f.gained if f.gained_what == "acres" else None,
            objective=f.objective,
            gained=f"{f.gained} {f.gained_what}" if resolved and f.gained_what and f.gained
            else None,
            defenders_destroyed=f.defenders_lost,
        )
    if isinstance(f, ib_packet.Forces):
        lost = None if f.returned is None else \
            {u: max(0, n - f.returned.get(u, 0)) for u, n in f.sent.items()}
        return AttackForces(
            attack_id=attack_id.lower(), sent=f.sent, resolved=f.won is not None,
            success=f.won, regions_captured=f.land_taken, lost=lost,
            returned=f.returned, outcome=f.outcome,
        )
    sent = {u: getattr(f, u) for u in bre_packet.UNITS}
    lost = f.lost()
    return AttackForces(
        attack_id=attack_id.lower(),
        sent=sent,
        carriers=f.carriers,
        resolved=lost is not None,
        success=f.success,
        regions_captured=f.regions_captured,
        loss_percent=None if f.loss_fraction is None else round(f.loss_fraction * 100, 1),
        lost=lost,
        returned=None if lost is None else {u: sent[u] - lost[u] for u in sent},
        defenders_destroyed=f.defenders_destroyed,
    )
