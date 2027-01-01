"""Management API league management endpoints"""

import html
import shutil
from datetime import timedelta, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import func, text
from sqlalchemy.orm import Session, object_session

from backend.core.config import get_config
from backend.core.database import get_db
from backend.core.scope import Scope, get_scope, runs_touching, get_read_scope
from backend.core.security import require_admin
from backend.logging_config import get_logger
from backend.core.clock import utcnow
from backend.schemas.league_status import LeagueStatusResponse, LeagueStatusRow
from backend.schemas.turnaround import TurnaroundDay, TurnaroundResponse, TurnaroundSeries
from backend.services import audit, game_status, recon_request, turnaround
from backend.services.games import MAX_BBS_INDEX, game_for_letter
from backend.services.providers.immortal_barons import valid_board_key
from backend.services.league_utils import quarantine_deliveries
from backend.models.database import (
    Client,
    FtnAddress,
    League,
    LeagueMembership,
    Packet,
    ProcessingRun,
    ProcessingRunDay,
    ProcessingRunFile,
    SequenceAlert,
    SysopUser,
)
from backend.schemas.common import MessageResponse
from backend.schemas.leagues import (
    NodelistGenerateResponse,
    AddMemberRequest,
    FtnAddressRef,
    LeagueCreate,
    LeagueDeleteRequest,
    LeagueDetailResponse,
    LeagueGameInfo,
    LeagueResponse,
    LeagueScoreFile,
    LeagueStats,
    LeagueUpdate,
    MemberResponse,
    NewLeague,
    NewLeagueForm,
    NodelistInfo,
    SetupImage,
    SetupStarted,
    SetUpAgain,
    UpdateMemberRequest,
)

logger = get_logger(context="management_leagues")

router = APIRouter()


@router.get("", response_model=List[LeagueResponse], summary="List All Leagues")
async def list_leagues(
    scope: Scope = Depends(get_scope),
    db: Session = Depends(get_db),
):
    """
    List all leagues with member counts

    **Returns:** List of all leagues

    **Example:**
    ```bash
    curl -X GET "https://hub.example.com/management/api/v1/leagues" \\
      -b cookies.txt
    ```
    """
    query = db.query(League)
    if not scope.is_admin:
        query = query.filter(scope.league_clause(League.id))
    leagues = query.all()

    league_list = []
    for league in leagues:
        member_count = (
            db.query(LeagueMembership)
            .filter(
                LeagueMembership.league_id == league.id,
                LeagueMembership.is_active == True,
            )
            .count()
        )

        league_list.append(
            LeagueResponse(
                id=league.id,
                league_id=league.league_id,
                game_type=league.game_type,
                full_id=league.full_id,
                name=league.name,
                description=league.description,
                hub_fidonet_address=league.hub_fidonet_address,
                hub_routes_mail=league.hub_routes_mail,
                **_recon_fields(league),
                is_active=league.is_active,
                member_count=member_count,
            )
        )

    return league_list


def _recon_fields(league: League) -> dict:
    return {"recon_request": bool(league.recon_request),
            "recon_request_minutes": league.recon_request_minutes or recon_request.DEFAULT_MINUTES,
            "recon_requested_at": league.recon_requested_at,
            "ib_hub_relay": bool(league.ib_hub_relay),
            # Not a recon field, but every league response carries it too.
            "is_test": bool(league.is_test)}


@router.get("/new", response_model=NewLeagueForm, summary="New League's Form")
async def new_league_form(
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    What New League's form offers (admin only): the images a league's game can
    be made from, newest first; the league numbers already in use, of any game;
    and why Set Up cannot work on this hub, if anything ([games] root unset,
    say).
    """
    from backend.models.database import GameImage
    from backend.services.league_games import games_config
    from backend.services.league_setup import hub_index

    config = get_config()._raw
    problems = []
    if games_config(config).root is None:
        problems.append("[games] root is not set in config.toml, so the hub has nowhere to "
                        "put a league's game.")
    images = (db.query(GameImage)
              .order_by(GameImage.created_at.desc(), GameImage.id.desc()).all())
    return NewLeagueForm(
        hub_index=hub_index(config),
        images=[SetupImage(id=i.id, dirname=i.dirname, game_type=i.game_type,
                           version=i.version) for i in images],
        used_ids=sorted(l.full_id for l in db.query(League).all()),
        problems=problems,
    )


@router.post("/setup", response_model=SetupStarted, status_code=202, summary="Set Up a New League")
async def set_up_league(
    body: NewLeague,
    http_request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Make a new league and its game (admin only): the league, disabled; and the
    hub's game for it, copied from a golden image, its bbs.cfg written and a
    nodelist with the hub alone put in it, then checked by preflight.

    Answers 202 at once. The setup is an order in the league's reset history
    (kind "setup"); follow it with `GET /leagues/{id}/resets/{setup_id}`, or
    the league's `game.state`: `provisioning`, then `installed`, or `failed`
    with the folder it made removed.

    Nothing runs in the game until its first reset, sent from Game Reset with
    settings the admin chose; that makes it `ready`. The league can be enabled
    only then.

    409: the number is used by a league of any game, the folder already
    exists, the hub address is taken, or a reset is under way. 422: anything
    else the form got wrong, or no usable image.
    """
    from backend.services import league_setup

    config = get_config()._raw
    try:
        order = league_setup.start(
            db, config, number=body.league_id, game_type=body.game_type.upper(),
            name=body.name, hub_address=body.hub_fidonet_address, image_id=body.image_id,
            username=current_user.username, description=body.description)
    except league_setup.SetupRefused as e:
        db.rollback()
        raise HTTPException(status_code=e.status, detail=str(e))
    league = order.league or db.get(League, order.league_id)
    audit.record(db, "league.set_up", actor=current_user, target=league,
                 detail=f"{league.name}, from {league.install.image.dirname}", request=http_request)
    db.commit()
    league_setup.schedule(order.id, config)
    logger.info(f"Setting up {league.full_id} for {current_user.username}")
    return SetupStarted(league_id=league.id, full_id=league.full_id, setup_id=order.id)


@router.post("/{league_id}/setup", response_model=SetupStarted, status_code=202,
             summary="Set Up Again")
async def set_up_again(
    league_id: int,
    body: SetUpAgain,
    http_request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Set up a league whose setup failed, once the cause is fixed (admin only).
    As Set Up, from the same image unless another is given. 409 unless the
    league's game is `failed`.
    """
    from backend.services import league_setup

    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    config = get_config()._raw
    try:
        order = league_setup.again(db, config, league, current_user.username, body.image_id)
    except league_setup.SetupRefused as e:
        db.rollback()
        raise HTTPException(status_code=e.status, detail=str(e))
    audit.record(db, "league.set_up", actor=current_user, target=league,
                 detail=f"again, from {league.install.image.dirname}", request=http_request)
    db.commit()
    league_setup.schedule(order.id, config)
    return SetupStarted(league_id=league.id, full_id=league.full_id, setup_id=order.id)


@router.get("/{league_id}", response_model=LeagueDetailResponse, summary="Get League Details")
async def get_league(
    league_id: int,
    scope: Scope = Depends(get_scope),
    db: Session = Depends(get_db),
):
    """
    Get detailed information about a specific league

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Returns:** League details with members and stats

    **Example:**
    ```bash
    curl -X GET "https://hub.example.com/management/api/v1/leagues/1" \\
      -b cookies.txt
    ```
    """
    scope.require_league(league_id)
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    # Get all league members
    memberships = (
        db.query(LeagueMembership)
        .filter(LeagueMembership.league_id == league_id)
        .all()
    )

    members = [_member_response(m) for m in memberships if m.client]
    if not scope.is_admin:
        # A member sees the league as its nodelist shows it: who is in it, at
        # what index and address. Not the hub's paths, other BBSes' OAuth ids,
        # or which BBSes could be added.
        members = [_public_member(m) for m in members if m.is_active]

    # Get available clients (not already in this league)
    member_client_ids = [m.client_id for m in memberships]
    if member_client_ids:
        available_clients = (
            db.query(Client)
            .filter(
                Client.id.notin_(member_client_ids),
                Client.is_active == True,
            )
            .all()
        )
    else:
        available_clients = db.query(Client).filter(Client.is_active == True).all()

    available_list = [
        {
            "id": c.id,
            "bbs_name": c.bbs_name,
            "client_id": c.client_id,
            "ftn_addresses": [r.model_dump() for r in _address_refs(c)],
            # A BBS keeps one index across leagues; the form starts from it.
            "other_leagues": sorted(
                (
                    {"full_id": m.league.full_id, "bbs_index": m.bbs_index}
                    for m in c.league_memberships
                    if m.is_active and m.league
                ),
                key=lambda o: o["full_id"],
            ),
        }
        for c in available_clients
    ]

    # Get statistics
    stats = LeagueStats(
        total_packets=db.query(Packet).filter(Packet.league_id == league_id).count(),
        # processed_at, not is_processed: only nodelists ever set the flag, so
        # this said 0 for every league with years of traffic.
        processed_packets=db.query(Packet)
        .filter(
            Packet.league_id == league_id,
            Packet.processed_at.isnot(None),
        )
        .count(),
        # A run takes every league at once and never sets its league_id; it is
        # this league's by the leagues it recorded (as Scope.run_clause). Runs
        # retention has rolled up are counted by day (#223).
        processing_runs=db.query(ProcessingRun).filter(runs_touching([league_id])).count()
        + (db.query(func.coalesce(func.sum(ProcessingRunDay.runs), 0))
           .filter(ProcessingRunDay.league_id == league_id).scalar() or 0),
    )

    coordinator_key, coordinator_key_problem = _coordinator_key(league)

    return LeagueDetailResponse(
        id=league.id,
        league_id=league.league_id,
        game_type=league.game_type,
        full_id=league.full_id,
        name=league.name,
        description=league.description,
        hub_fidonet_address=league.hub_fidonet_address,
        hub_routes_mail=league.hub_routes_mail,
        hub_index=game_status.hub_index_from(get_config()._raw),
        **_recon_fields(league),
        dosemu_path=league.dosemu_path if scope.is_admin else None,
        game_executable=league.game_executable if scope.is_admin else None,
        is_active=league.is_active,
        members=members,
        available_clients=available_list if scope.is_admin else [],
        stats=stats,
        nodelist=_nodelist_info(league),
        coordinator_key=coordinator_key,
        coordinator_key_problem=coordinator_key_problem if scope.is_admin else None,
        game=_game_info(league) if scope.is_admin else None,
        ib_hub_players=_hub_players(league) if scope.is_admin else [],
    )


def _hub_players(league: League) -> List[str]:
    """IB: the realms played on the hub's own board, which RELAY shuts out."""
    from backend.services.ib_hub_game import hub_players
    try:
        return hub_players(get_config()._raw, league)
    except Exception as e:  # the league page must still load
        logger.warning(f"Could not read the hub's realms for {league.full_id}: {e}")
        return []


def _game_info(league: League) -> Optional[LeagueGameInfo]:
    from backend.services.league_games import league_game

    row = league.install
    if row is None:
        return None
    from backend.models.database import GameReset

    install = league_game(get_config()._raw, league)
    image = row.image
    setup = (object_session(league).query(GameReset)
             .filter(GameReset.league_id == league.id, GameReset.kind == "setup")
             .order_by(GameReset.id.desc()).first())
    return LeagueGameInfo(
        folder=row.folder,
        path=str(install.folder) if install else None,
        state=row.state,
        runs=bool(install and install.runnable),
        image=f"{image.version} ({image.dirname})" if image else None,
        preflight_ok=row.preflight_ok,
        preflight_at=row.preflight_at.replace(tzinfo=timezone.utc) if row.preflight_at else None,
        preflight_problems=row.preflight_problems or [],
        setup_id=setup.id if setup else None,
        setup_status=setup.status if setup else None,
        setup_error=setup.error if setup else None,
        can_enable=row.state == "ready" and row.preflight_ok is True,
    )


def _check_can_enable(league: League) -> None:
    """A league with a game of the hub's is enabled only once that game is
    ready and its latest preflight passed: before, it has no settings, or
    something in it could touch another league."""
    row = league.install
    if row is None:
        return
    if row.state != "ready":
        why = {"provisioning": "is still being set up",
               "installed": "has had no reset yet: send its first from Game Reset",
               "failed": "failed to set up: set it up again"}.get(row.state, f"is {row.state}")
        raise HTTPException(status_code=409, detail=f"{league.full_id} can't be enabled: its "
                                                    f"game {why}.")
    if row.preflight_ok is not True:
        raise HTTPException(status_code=409, detail=f"{league.full_id} can't be enabled until "
                                                    f"its game passes preflight. Run Preflight "
                                                    f"on the league page.")


@router.post("/{league_id}/preflight", response_model=LeagueGameInfo, summary="Run Preflight")
async def run_preflight(
    league_id: int,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Check the hub's game for this league (admin only): that its folders are its
    own and no other league's, that its bbs.cfg names this league, its hub
    address and (BRE, FE) its own INBOUND in DOS 8.3 names, that its nodes file
    matches the memberships, and that its image matches its manifest. The hub
    runs the same checks at startup.

    The result is kept, and shown on the league page until the next check.

    **Returns:** the league's game, with `preflight_ok` and `preflight_problems`;
    404 if the hub has no game for the league; 409 if its setup failed
    """
    from backend.services import preflight

    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    if league.install is None:
        raise HTTPException(status_code=404, detail=f"The hub has no game for {league.full_id}")
    if league.install.state == "failed":
        # preflight.run skips a failed setup: there is no game to check.
        raise HTTPException(status_code=409, detail=(
            f"{league.full_id}'s game setup failed, so there is nothing to check yet. "
            "Set the game up again first."))
    problems = preflight.run(db, get_config()._raw, [league])[league.full_id]
    logger.info(f"Preflight of {league.full_id} by {current_user.username}: "
                + ("; ".join(problems) or "ok"))
    db.refresh(league)
    return _game_info(league)


@router.post("/{league_id}/recon-request", response_model=MessageResponse, status_code=202,
             summary="Send a Recon Request Now")
async def send_recon_request(
    league_id: int,
    http_request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    BRE and FE only (admin only): have the hub's game ask every board for a
    Recon Update now, whether or not the league's timed request is on. It runs
    in the background as the timed one does, a REQUEST then a processing run,
    and leaves the timer's schedule (`recon_requested_at`) alone. The outcome
    is in the hub's log and the processing runs.

    **Returns:** 202 once queued; 400 for an IB league; 404 for an unknown
    league or one the hub has no game for; 409 when its game can't run or a
    request is already on its way
    """
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    config = get_config()._raw
    refused = recon_request.cannot_send_now(config, league)
    if refused is not None:
        raise HTTPException(status_code=refused[0], detail=refused[1])
    audit.record(db, "league.recon_requested", actor=current_user, target=league,
                 request=http_request)
    db.commit()
    recon_request.schedule_now(league, config)
    logger.info(f"Recon request now for {league.full_id} by {current_user.username}")
    return MessageResponse(message=f"Recon request for {league.full_id} queued: the hub's game "
                                   f"asks every board, and each answers on its next run")


def _coordinator_key(league: League) -> tuple[Optional[str], Optional[str]]:
    """An Immortal Barons league's Coordinator key and, if there is none, why.
    (None, None) for a game that has no such key."""
    if league.game_type != "I":
        return None, None
    from backend.core.config import get_config
    from backend.services.providers import provider_for
    return provider_for(league.game_type).coordinator_key(get_config(), league)


# The score files a league page shows, best first, and what each ranks. The
# news files are left out: they are the day's events, not standings (#127).
# So is SCORES.ANS: the rankings above already cover what it shows.
SCORE_LABELS = {
    "PLYSCORE.ANS": "Players by score",
    "PLYWORTH.ANS": "Players by net worth",
    "PLYLAND.ANS": "Players by land",
    "PLYWLAND.ANS": "Players by net worth density",
    "BBSSCORE.ANS": "Boards by score",
    "BBSWORTH.ANS": "Boards by net worth",
    "BBSLAND.ANS": "Boards by land",
    "BBSWLAND.ANS": "Boards by net worth density",
}


@router.get("/{league_id}/scores", response_model=List[LeagueScoreFile],
            summary="League Scores")
async def get_league_scores(
    league_id: int,
    scope: Scope = Depends(get_scope),
    db: Session = Depends(get_db),
):
    """
    The league's current standings: the newest copy of each score file the
    hub's game wrote (players and boards, by score, net worth, land and net
    worth density), with when it was made and the processing run that made
    it. Not the news files. Empty for a league whose game has written none,
    or for a game that writes none (Immortal Barons).

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Example:**
    ```bash
    curl -X GET "https://hub.example.com/management/api/v1/leagues/1/scores" \\
      -b cookies.txt
    ```
    """
    from sqlalchemy import func
    from backend.services.log_prettify import ansi_to_html

    scope.require_league(league_id)
    if db.query(League.id).filter(League.id == league_id).first() is None:
        raise HTTPException(status_code=404, detail="League not found")

    newest = (
        db.query(func.max(ProcessingRunFile.id))
        .filter(ProcessingRunFile.league_id == league_id,
                ProcessingRunFile.file_type == "score",
                ProcessingRunFile.file_data != None,  # noqa: E711 (retention blanks old ones)
                func.upper(ProcessingRunFile.filename).in_(list(SCORE_LABELS)))
        .group_by(func.upper(ProcessingRunFile.filename))
    )
    rows = db.query(ProcessingRunFile).filter(ProcessingRunFile.id.in_(newest)).all()
    order = list(SCORE_LABELS)
    rows.sort(key=lambda r: order.index(r.filename.upper()))

    files = []
    for row in rows:
        try:
            body = await ansi_to_html(row.file_data)
        except Exception:
            # Rendered as HTML; the raw text is game output carrying names
            # players chose.
            body = html.escape(row.file_data)
        files.append(LeagueScoreFile(
            filename=row.filename.upper(), label=SCORE_LABELS[row.filename.upper()],
            generated_at=row.created_at.replace(tzinfo=timezone.utc),
            processing_run_id=row.processing_run_id, file_data_html=body))
    return files


@router.get("/{league_id}/member-status", response_model=LeagueStatusResponse,
            summary="League Member Status")
def get_league_member_status(
    league_id: int,
    scope: Scope = Depends(get_read_scope),
    db: Session = Depends(get_db),
):
    """
    Each active member of the league: its polls, its queue, and what the hub's
    copy of the game says about it. A sysop sees all of that for the BBSes they
    own; for the others, only the game's view (`restricted`), which the
    league's players see in-game anyway.

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Example:**
    ```bash
    curl -X GET "https://hub.example.com/management/api/v1/leagues/1/member-status" \\
      -b cookies.txt
    ```
    """
    scope.require_league(league_id)
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    config = get_config()
    found = game_status.for_league(
        db, league, game_status.hub_index_from(config),
        Path(config.get("server", {}).get("data_dir", "./data")), config)
    since = game_status.tracking_since(db)
    return LeagueStatusResponse(
        tracking_since=since.replace(tzinfo=timezone.utc) if since else None,
        rows=[LeagueStatusRow.of(s, restricted=not scope.sees_client(s.client.id)) for s in found])


@router.get("/{league_id}/turnaround", response_model=TurnaroundResponse,
            summary="League Turnaround Per Board")
def get_league_turnaround(
    league_id: int,
    measure: str = Query("journey", description="journey, cycle or pickup"),
    days: int = Query(30, ge=1, le=365),
    scope: Scope = Depends(get_read_scope),
    db: Session = Depends(get_db),
):
    """
    How long each board of a BRE or FE league takes, per UTC day: the median,
    minimum and maximum in minutes, and the number of samples.

    - `journey`: an op, trade deal or attack, from its send reaching the hub to
      its result reaching the hub, credited to the target board.
    - `cycle`: the gap between successive Recon Updates from the board reaching
      the hub's game: how often its maintenance runs and sends.
    - `pickup`: how long a packet waited at the hub before its board took it.

    Samples over the ceiling (3 days) are counted in `dropped`, not plotted.
    IB reports its own round trip on the member status instead (400 here).

    **Example:**
    ```bash
    curl "https://hub.example.com/management/api/v1/leagues/4/turnaround?measure=cycle&days=90" \\
      -b cookies.txt
    ```
    """
    scope.require_league(league_id)
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    if measure not in turnaround.MEASURES:
        raise HTTPException(status_code=400, detail=f"measure must be one of "
                            f"{', '.join(turnaround.MEASURES)}")
    hub = game_status.hub_index_from(get_config())
    try:
        found = turnaround.for_league(db, league, measure, utcnow() - timedelta(days=days), hub)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    names = {m.bbs_index: m.client.bbs_name for m in league.memberships
             if m.is_active and m.client is not None and m.bbs_index is not None}
    return TurnaroundResponse(
        league_id=league.id, measure=measure, measure_label=turnaround.MEASURES[measure],
        days=days, ceiling_minutes=turnaround.CEILING.total_seconds() / 60,
        series=[TurnaroundSeries(
            bbs_index=s.board, bbs_name=names.get(s.board), n=s.n, median=s.median,
            dropped=s.dropped, days=[TurnaroundDay(**vars(d)) for d in s.days])
            for s in found])


@router.post("", response_model=LeagueResponse, summary="Create League")
async def create_league(
    request: LeagueCreate,
    http_request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Create a new league (admin only)

    **Request Body:**
    - `league_id`: 3-digit league number (e.g., "555")
    - `game_type`: "B" for BRE, "F" for Falcon's Eye or "I" for Immortal Barons
    - `name`: Display name for the league
    - `description`: Optional description
    - `dosemu_path`: Path to DOSemu installation (optional)
    - `game_executable`: Game executable name (optional)
    - `is_active`: Whether league is active (default: true)

    **Returns:** Created league

    **Example:**
    ```bash
    curl -X POST "https://hub.example.com/management/api/v1/leagues" \\
      -H "Content-Type: application/json" \\
      -d '{"league_id": "555", "game_type": "B", "name": "BRE League 555"}' \\
      -b cookies.txt
    ```
    """
    # Check if league already exists
    existing = (
        db.query(League)
        .filter(
            League.league_id == request.league_id,
            League.game_type == request.game_type,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=400,
            detail="League with this ID and game type already exists",
        )

    _check_hub_address_is_free(db, request.hub_fidonet_address)

    league = League(
        league_id=request.league_id,
        game_type=request.game_type,
        name=request.name,
        description=request.description,
        dosemu_path=request.dosemu_path,
        game_executable=request.game_executable,
        hub_fidonet_address=request.hub_fidonet_address,
        hub_routes_mail=(
            request.hub_routes_mail if request.hub_routes_mail is not None else True
        ),
        is_active=request.is_active if request.is_active is not None else True,
    )
    db.add(league)
    db.flush()
    audit.record(db, "league.created", actor=current_user, target=league,
                 detail=league.name, request=http_request)
    db.commit()
    db.refresh(league)

    logger.info(f"Created league {league.full_id} by {current_user.username}")

    return LeagueResponse(
        id=league.id,
        league_id=league.league_id,
        game_type=league.game_type,
        full_id=league.full_id,
        name=league.name,
        description=league.description,
        hub_fidonet_address=league.hub_fidonet_address,
        hub_routes_mail=league.hub_routes_mail,
        **_recon_fields(league),
        is_active=league.is_active,
        member_count=0,
    )


@router.put("/{league_id}", response_model=LeagueResponse, summary="Update League")
async def update_league(
    http_request: Request,
    league_id: int,
    request: LeagueUpdate,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Update a league (admin only)

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Request Body:**
    - `name`: New display name (optional)
    - `description`: New description (optional)
    - `dosemu_path`: New DOSemu path (optional)
    - `game_executable`: New game executable (optional)
    - `hub_fidonet_address`: The hub's own FidoNet address in this league
      (optional). Nodelist generation is blocked until this is set.
    - `hub_routes_mail`: whether the hub's nodelist entry carries the game's
      HOST routing directive (optional).
    - `recon_request`: BRE and FE only: whether the hub's game asks every board
      for a Recon Update on a timer (optional).
    - `recon_request_minutes`: how often, 30 to 10080 (optional).
    - `ib_hub_relay`: Immortal Barons only: write the hub's roster line as
      `1 RELAY`, so players see the hub's board only in Travel Times, and the
      hub's game takes no realms (optional). On by default for a new IB league.
    - `is_test`: a test league, not for the public (optional). The join form
      labels it "Test" and lists it after the public ones; it can still be
      applied for.
    - `is_active`: New active status (optional)

    **Returns:** Updated league

    **Example:**
    ```bash
    curl -X PUT "https://hub.example.com/management/api/v1/leagues/1" \\
      -H "Content-Type: application/json" \\
      -d '{"name": "Updated Name", "is_active": false}' \\
      -b cookies.txt
    ```
    """
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    before = {f: getattr(league, f) for f in
              ("name", "description", "hub_fidonet_address", "hub_routes_mail", "is_active",
               "recon_request", "recon_request_minutes", "ib_hub_relay", "is_test")}
    if request.name is not None:
        league.name = request.name
    if request.description is not None:
        league.description = request.description.strip() or None
    if request.dosemu_path is not None:
        league.dosemu_path = request.dosemu_path if request.dosemu_path else None
    if request.game_executable is not None:
        league.game_executable = request.game_executable if request.game_executable else None
    if request.hub_fidonet_address is not None:
        _check_hub_address_is_free(db, request.hub_fidonet_address)
        league.hub_fidonet_address = request.hub_fidonet_address or None
    if request.hub_routes_mail is not None:
        league.hub_routes_mail = request.hub_routes_mail
    if request.recon_request:
        if league.game_type not in recon_request.GAMES:
            raise HTTPException(status_code=400,
                                detail="A timed recon request is for BRE and FE leagues only")
    if request.recon_request is not None:
        league.recon_request = request.recon_request
    if request.recon_request_minutes is not None:
        league.recon_request_minutes = request.recon_request_minutes
    if request.ib_hub_relay is not None:
        if request.ib_hub_relay and league.game_type != "I":
            raise HTTPException(status_code=400, detail="Marking the hub's board RELAY is "
                                                        "for Immortal Barons leagues only")
        league.ib_hub_relay = request.ib_hub_relay
    if request.is_test is not None:
        league.is_test = request.is_test
    if request.is_active is not None:
        if request.is_active and not league.is_active:
            _check_can_enable(league)
        league.is_active = request.is_active

    changes = [f"{f}: {old!r} -> {getattr(league, f)!r}"
               for f, old in before.items() if getattr(league, f) != old]
    if changes:
        audit.record(db, "league.updated", actor=current_user, target=league,
                     detail="; ".join(changes), request=http_request)
    db.commit()
    db.refresh(league)

    logger.info(f"Updated league {league.full_id} by {current_user.username}")
    if any(getattr(league, f) != before[f]
           for f in ("hub_fidonet_address", "hub_routes_mail", "ib_hub_relay")):
        _regenerate_nodelist(db, league)

    member_count = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.league_id == league.id,
            LeagueMembership.is_active == True,
        )
        .count()
    )

    return LeagueResponse(
        id=league.id,
        league_id=league.league_id,
        game_type=league.game_type,
        full_id=league.full_id,
        name=league.name,
        description=league.description,
        hub_fidonet_address=league.hub_fidonet_address,
        hub_routes_mail=league.hub_routes_mail,
        **_recon_fields(league),
        is_active=league.is_active,
        member_count=member_count,
    )


@router.delete("/{league_id}", response_model=MessageResponse, summary="Delete League")
async def delete_league(
    league_id: int,
    request: LeagueDeleteRequest,
    http_request: Request,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Delete a league and ALL associated data (admin only).

    Permanently removes: league record, member associations, packets, processing
    runs, sequence alerts, realm names, the hub game's record, and the packet
    files and nodelist directory on disk. The hub game's folder and the
    league's reset backups are archived first, in
    `<data_dir>/league_archives/<015B>-<UTC time>/`, then the folder leaves
    `[games] root`, so the number can be set up again. 409 while the league's
    game is being set up or reset; 500, deleting nothing, if the archive can't
    be written.

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Request Body:**
    - `confirmation_name`: Must match the league's confirmation name, e.g. `BRE_014`

    **Returns:** Success message
    """
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    # Validate confirmation name (e.g., "BRE_014" or "FE_555"). A row from
    # before game_type was validated can hold an unknown letter; it must still
    # be deletable, so fall back to the letter itself.
    try:
        game = game_for_letter(league.game_type)
    except KeyError:
        game = None
    game_name = game.code if game else league.game_type
    expected_name = f"{game_name}_{league.league_id}"
    if request.confirmation_name != expected_name:
        raise HTTPException(
            status_code=400,
            detail=f"Confirmation name does not match. Expected: {expected_name}",
        )

    # A setup or reset under way is still writing the game's rows and folder.
    from backend.models.database import GameReset
    busy = (db.query(GameReset)
            .filter(GameReset.league_id == league.id, GameReset.status == "applying").first())
    if busy is not None:
        what = "set up" if busy.kind == "setup" else "reset"
        raise HTTPException(status_code=409,
                            detail=f"{league.full_id} is being {what}; delete it when that ends")

    league_name = league.full_id
    league_id_str = league.league_id

    # The hub's game for it, and its reset backups, into an archive before
    # anything goes; the folder leaves [games] root once the delete commits.
    import asyncio
    from backend.services import league_archive
    raw_config = get_config()._raw
    try:
        archived = await asyncio.to_thread(
            league_archive.archive, raw_config, league.full_id,
            league.install.folder if league.install else None)
    except Exception as e:
        logger.exception(f"Could not archive {league.full_id}'s game: {e}")
        raise HTTPException(status_code=500, detail=f"{league.full_id}'s game could not be "
                            f"archived, so nothing was deleted: {e}")
    kept = archived.describe() if archived else ""

    # Collect packet filenames for disk cleanup using raw SQL (no ORM tracking)
    result = db.execute(
        text("SELECT filename FROM packets WHERE league_id = :lid"), {"lid": league_id}
    )
    packet_filenames = [row[0] for row in result]

    # Delete in FK dependency order using raw SQL to bypass SQLAlchemy
    # relationship machinery. Every table that names the league, or one of its
    # packets or runs, goes first: with foreign keys enforced, anything left
    # pointing at them fails the delete, and before they were it was orphaned.
    # Recorded first, while the league is there to describe. The event keeps
    # its id and name; it does not reference the row.
    audit.record(db, "league.deleted", actor=current_user, target=league,
                 detail=f"with {len(packet_filenames)} packets" + (f"; {kept}" if kept else ""),
                 request=http_request)
    lid = {"lid": league_id}
    packets = "SELECT id FROM packets WHERE league_id = :lid"
    runs = "SELECT id FROM processing_runs WHERE league_id = :lid"
    for statement in (
        f"DELETE FROM attack_sightings WHERE league_id = :lid OR packet_id IN ({packets})",
        f"DELETE FROM traffic_sightings WHERE league_id = :lid OR packet_id IN ({packets})",
        f"DELETE FROM league_game_settings WHERE league_id = :lid OR packet_id IN ({packets})",
        "DELETE FROM game_resets WHERE league_id = :lid",
        "DELETE FROM sequence_alerts WHERE league_id = :lid",
        f"DELETE FROM realm_names WHERE league_id = :lid OR packet_id IN ({packets})",
        # The row; the game's folder is archived above and removed below.
        "DELETE FROM league_games WHERE league_id = :lid",
        "DELETE FROM processing_run_leagues WHERE league_id = :lid",
        "DELETE FROM processing_run_days WHERE league_id = :lid",
        f"DELETE FROM processing_run_items WHERE league_id = :lid OR processing_run_id IN ({runs})",
        f"DELETE FROM processing_run_files WHERE league_id = :lid OR processing_run_id IN ({runs})",
        # A run can carry other leagues' packets; they keep their rows.
        f"UPDATE packets SET processing_run_id = NULL WHERE processing_run_id IN ({runs})",
        "DELETE FROM packets WHERE league_id = :lid",
        "DELETE FROM processing_runs WHERE league_id = :lid",
        "DELETE FROM league_memberships WHERE league_id = :lid",
        "DELETE FROM client_league_polls WHERE league_id = :lid",
        "DELETE FROM leagues WHERE id = :lid",
    ):
        db.execute(text(statement), lid)
    try:
        db.commit()
    except Exception:
        db.rollback()
        league_archive.discard(archived)
        raise
    await asyncio.to_thread(league_archive.finish, archived)

    # Clean up packet files from disk
    data_dir = league_archive.data_dir(raw_config)
    for filename in packet_filenames:
        if Path(filename).name != filename:
            continue        # never a path: every name passed parse_packet_filename
        for subdir in ("inbound", "outbound", "processed"):
            filepath = data_dir / "packets" / subdir / filename
            if filepath.exists():
                filepath.unlink()
                logger.info(f"Deleted packet file {filepath}")

    # Delete nodelist directory. Skip it for an unknown game: older code filed
    # those under fe/, where the directory may belong to a real FE league.
    if game:
        nodelist_dir = data_dir / "nodelists" / game.key / league_id_str
        if nodelist_dir.exists():
            shutil.rmtree(nodelist_dir)
            logger.info(f"Deleted nodelist directory {nodelist_dir}")

    logger.info(f"Deleted league {league_name} and all associated data by {current_user.username}"
                + (f"; {kept}" if kept else ""))

    return {"message": f"League {league_name} deleted successfully" + (f"; {kept}" if kept else "")}


def _check_hub_address_is_free(db: Session, address: Optional[str]) -> None:
    """400 if a BBS holds this address. The hub is not a client, so its
    per-league address lives on the league -- and the same address may serve
    several leagues -- but it must never be one a BBS also answers to."""
    if not address or not address.strip():
        return
    holder = db.query(FtnAddress).filter(FtnAddress.address == address.strip()).first()
    if holder:
        raise HTTPException(
            status_code=400,
            detail=f"{address.strip()} belongs to {holder.client.bbs_name}; the hub needs its own address",
        )


# Member management endpoints

def _check_bbs_index(db: Session, league_id: int, bbs_index: int,
                     exclude_membership_id: Optional[int] = None) -> None:
    """Raise 400 unless bbs_index is in range and free in this league."""
    if not (1 <= bbs_index <= MAX_BBS_INDEX):
        raise HTTPException(status_code=400, detail=f"BBS ID must be between 1 and {MAX_BBS_INDEX}")
    from backend.services.applications import hub_index
    if bbs_index == hub_index():
        # The nodelist generator leaves a member on the hub's index out (#374).
        raise HTTPException(status_code=400,
                            detail=f"BBS ID {bbs_index} is the hub's own in every league")
    query = db.query(LeagueMembership).filter(
        LeagueMembership.league_id == league_id,
        LeagueMembership.bbs_index == bbs_index,
        LeagueMembership.is_active == True,
    )
    if exclude_membership_id is not None:
        query = query.filter(LeagueMembership.id != exclude_membership_id)
    holder = query.first()
    if holder:
        raise HTTPException(
            status_code=400,
            detail=f"BBS ID {bbs_index} is already assigned to {holder.client.bbs_name} in this league",
        )


def _check_ftn_address(db: Session, client: Client, ftn_address_id: int) -> FtnAddress:
    """The address, if it is one of this client's own; 400 otherwise.

    Addresses are unique across the hub and owned by a BBS, so a membership
    can only use one its BBS already holds -- which is what stops two BBSes
    sharing an address. Assigning a new one happens on the client.
    """
    address = db.query(FtnAddress).filter(FtnAddress.id == ftn_address_id).first()
    if not address:
        raise HTTPException(status_code=400, detail="FTN address not found")
    if address.client_id != client.id:
        raise HTTPException(
            status_code=400,
            detail=f"{address.address} belongs to {address.client.bbs_name}, not {client.bbs_name}",
        )
    return address


def _address_refs(client: Client) -> List[FtnAddressRef]:
    return [FtnAddressRef(id=a.id, address=a.address) for a in client.ftn_addresses]


def _public_member(member: MemberResponse) -> MemberResponse:
    return member.model_copy(update={"client_oauth_id": None, "client_ftn_addresses": [],
                                     "ftn_address_id": None})


def _member_response(membership: LeagueMembership) -> MemberResponse:
    client = membership.client
    return MemberResponse(
        membership_id=membership.id,
        client_id=client.id,
        bbs_name=client.bbs_name,
        bbs_index=membership.bbs_index,
        ftn_address_id=membership.ftn_address_id,
        fidonet_address=membership.fidonet_address,
        client_ftn_addresses=_address_refs(client),
        client_oauth_id=client.client_id,
        board_key=membership.board_key,
        joined_at=membership.joined_at.strftime("%Y-%m-%d %H:%M") if membership.joined_at else None,
        is_active=membership.is_active,
    )


@router.post("/{league_id}/members", response_model=MemberResponse, summary="Add Member")
async def add_member(
    league_id: int,
    request: AddMemberRequest,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Add a client to a league (admin only)

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Request Body:**
    - `client_id`: Database ID of the client to add
    - `bbs_index`: BBS index (1-255)
    - `ftn_address_id`: One of the client's own FTN addresses (assigned on the client)

    **Returns:** Created membership

    **Example:**
    ```bash
    curl -X POST "https://hub.example.com/management/api/v1/leagues/1/members" \\
      -H "Content-Type: application/json" \\
      -d '{"client_id": 1, "bbs_index": 2, "ftn_address_id": 7}' \\
      -b cookies.txt
    ```
    """
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    client = db.query(Client).filter(Client.id == request.client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    _check_bbs_index(db, league_id, request.bbs_index)
    address = _check_ftn_address(db, client, request.ftn_address_id)

    # Check if already a member
    existing = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.league_id == league_id,
            LeagueMembership.client_id == request.client_id,
        )
        .first()
    )

    if existing:
        # Reactivate if inactive and update values. What waited at its old
        # index isn't the new index's to collect (#416 F7).
        quarantine_deliveries(db, existing, request.bbs_index)
        existing.is_active = True
        existing.bbs_index = request.bbs_index
        existing.ftn_address = address
        db.commit()
        membership = existing
    else:
        # Create new membership
        membership = LeagueMembership(
            league_id=league_id,
            client_id=request.client_id,
            bbs_index=request.bbs_index,
            ftn_address=address,
            is_active=True,
        )
        db.add(membership)
        db.commit()
        db.refresh(membership)

    logger.info(f"Added {client.bbs_name} to league {league.full_id} by {current_user.username}")
    _regenerate_nodelist(db, league)

    return _member_response(membership)


def _regenerate_nodelist(db: Session, league: League) -> None:
    """Bring the league's nodelist up to date after a change to who is in it,
    or to the hub's own entry. Any reason it could not be is logged; the change
    stands either way, and Generate Nodelist on the league page says why."""
    from backend.core.config import get_config
    from backend.services.applications import regenerate_nodelists

    for problem in regenerate_nodelists(db, [league.id], get_config()):
        logger.warning(f"nodelist: {problem}")


def _data_dir() -> str:
    from backend.core.config import get_config

    return get_config().get("server", {}).get("data_dir", "./data")


def _nodelist_info(league: League) -> Optional[NodelistInfo]:
    from datetime import datetime

    from backend.services.nodelist_generator import find_nodelist

    path = find_nodelist(_data_dir(), league)
    if path is None:
        return None
    stat = path.stat()
    return NodelistInfo(
        filename=path.name,
        size=stat.st_size,
        modified_at=datetime.fromtimestamp(stat.st_mtime),
    )


@router.get("/{league_id}/nodelist", summary="Download Nodelist",
            response_class=FileResponse,
            responses={200: {"content": {"application/octet-stream": {}},
                             "description": "The generated nodelist file"}})
async def download_nodelist(
    league_id: int,
    scope: Scope = Depends(get_scope),
    db: Session = Depends(get_db),
):
    """
    Download the league's current BRNODES/FENODES nodelist.

    The same file nova_client fetches through the service API: the one the last
    processing run (or Generate Nodelist) wrote. Fetching it here does not mark
    it downloaded for any BBS.

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Returns:** the nodelist file; 404 if none has been generated yet
    """
    from backend.services.nodelist_generator import find_nodelist

    scope.require_league(league_id)
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    path = find_nodelist(_data_dir(), league)
    if path is None:
        raise HTTPException(status_code=404, detail=f"No nodelist has been generated for {league.full_id} yet")

    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


@router.post("/{league_id}/generate-nodelist", response_model=NodelistGenerateResponse, summary="Generate Nodelist")
async def generate_nodelist(
    league_id: int,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Generate the league's nodelist from the current membership (admin only):
    BRNODES/FENODES for the SR games, IBNODES (ibnodes.dat) for Immortal Barons.

    The file is written to the nodelists directory, where the console and the
    service API's bootstrap download serve it, and into the hub's own game as
    its nodes file (only if that changes it). The game sends it to every member
    on its next run, as it does when the file is edited by hand.

    A nodelist the same as the current one is not rewritten: the game sends one
    when its file changes, so rewriting it would change nothing, or send the
    same nodelist to every member again. `changed` says which happened.

    **Path Parameters:**
    - `league_id`: Database ID of the league

    **Returns:** `{"filename": ..., "members": <count>, "changed": <bool>,
    "warnings": [...]}`; `changed` is false when the membership gave the same
    nodelist as before, so nothing was written. A warning means the hub's game was not given the nodelist (the hub has no game for the league,
    say), so the members will not receive it.
    """
    from backend.core.config import get_config
    from backend.services.providers import provider_for

    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=404, detail="League not found")

    try:
        provider = provider_for(league.game_type)
    except KeyError:
        raise HTTPException(
            status_code=422,
            detail=f"League has unknown game type '{league.game_type}' — nodelist not generated",
        )

    from backend.services.nodelist_generator import find_nodelist

    before = find_nodelist(_data_dir(), league)
    before = before.read_bytes() if before is not None else None
    dest, problems = provider.generate_nodelist(db, get_config(), league)
    if dest is None:
        raise HTTPException(status_code=422, detail="; ".join(problems) or "Nodelist not generated")

    member_count = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.league_id == league_id,
            LeagueMembership.is_active == True,
            LeagueMembership.bbs_index.isnot(None),
        )
        .count()
    )

    changed = dest.read_bytes() != before
    logger.info(f"Generated nodelist {dest.name} for league {league.full_id} by {current_user.username}"
                + ("" if changed else "; unchanged, so not rewritten"))

    return {"filename": dest.name, "members": member_count, "changed": changed,
            "warnings": problems}


@router.delete("/{league_id}/members/{member_id}", response_model=MessageResponse, summary="Remove Member")
async def remove_member(
    league_id: int,
    member_id: int,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Remove a client from a league (admin only)

    **Path Parameters:**
    - `league_id`: Database ID of the league
    - `member_id`: Client ID to remove

    **Returns:** Success message

    **Example:**
    ```bash
    curl -X DELETE "https://hub.example.com/management/api/v1/leagues/1/members/2" \\
      -b cookies.txt
    ```
    """
    membership = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.league_id == league_id,
            LeagueMembership.client_id == member_id,
        )
        .first()
    )

    if not membership:
        raise HTTPException(status_code=404, detail="Membership not found")

    league = membership.league
    quarantine_deliveries(db, membership)     # #416 F7
    db.delete(membership)
    db.commit()

    logger.info(f"Removed member {member_id} from league {league_id} by {current_user.username}")
    _regenerate_nodelist(db, league)

    return {"message": "Member removed successfully"}


@router.patch("/{league_id}/members/{membership_id}", response_model=MemberResponse, summary="Edit Member")
async def update_member(
    league_id: int,
    membership_id: int,
    request: UpdateMemberRequest,
    current_user: SysopUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Edit a league membership's BBS index and/or FTN address (admin only)

    Both fields are validated before either is written, so a rejected edit
    leaves the membership exactly as it was. The league's nodelist is
    regenerated if the edit changed it.

    **Path Parameters:**
    - `league_id`: Database ID of the league
    - `membership_id`: Database ID of the membership

    **Request Body** (at least one):
    - `bbs_index`: New BBS index (1-255)
    - `ftn_address_id`: One of the client's own FTN addresses
    - `board_key`: Immortal Barons leagues only. The board's public signing key,
      the 64 hex characters its `-gen-board-key` printed; `""` removes it

    **Returns:** The updated membership

    **Example:**
    ```bash
    curl -X PATCH "https://hub.example.com/management/api/v1/leagues/1/members/1" \\
      -H "Content-Type: application/json" \\
      -d '{"bbs_index": 5, "ftn_address_id": 7}' \\
      -b cookies.txt
    ```
    """
    membership = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.id == membership_id,
            LeagueMembership.league_id == league_id,
        )
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Membership not found")

    if request.bbs_index is None and request.ftn_address_id is None and request.board_key is None:
        raise HTTPException(status_code=400,
                            detail="Nothing to change: give bbs_index, ftn_address_id and/or board_key")

    address = None
    if request.bbs_index is not None:
        _check_bbs_index(db, league_id, request.bbs_index, exclude_membership_id=membership_id)
    if request.ftn_address_id is not None:
        address = _check_ftn_address(db, membership.client, request.ftn_address_id)
    board_key = None
    if request.board_key is not None:
        if membership.league.game_type != "I":
            raise HTTPException(status_code=400,
                                detail="Only an Immortal Barons board has a signing key")
        try:
            board_key = valid_board_key(request.board_key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    before = (membership.bbs_index, membership.fidonet_address, membership.board_key)
    if request.bbs_index is not None:
        quarantine_deliveries(db, membership, request.bbs_index)     # #416 F7
        membership.bbs_index = request.bbs_index
    if address is not None:
        membership.ftn_address = address
    if request.board_key is not None:
        membership.board_key = board_key
    db.commit()
    db.refresh(membership)

    logger.info(
        f"Edited {membership.client.bbs_name} in league {membership.league.full_id}: "
        f"index {before[0]} -> {membership.bbs_index}, "
        f"address {before[1]} -> {membership.fidonet_address}"
        + (f", board key {'set' if membership.board_key else 'removed'}"
           if before[2] != membership.board_key else "")
        + f" by {current_user.username}"
    )
    if before != (membership.bbs_index, membership.fidonet_address, membership.board_key):
        _regenerate_nodelist(db, membership.league)

    return _member_response(membership)
