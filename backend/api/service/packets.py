"""Service API packet operations"""

import asyncio
import hashlib
import os
from datetime import timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.config import get_config
from backend.core.database import get_db
from backend.core.rate_limiter import _get_client_ip
from backend.core.security import get_current_client
from backend.logging_config import get_logger
from backend.models.database import Client, ClientLeaguePoll, League, LeagueMembership, Packet
from backend.schemas.packets import BINARY, PacketInfo, PacketListResponse, PacketUploadResponse
from backend.services.games import LEAGUE_ID_REGEX, game_for_letter, nodelist_game
from backend.services.league_utils import (QUARANTINED_HANDS_CHANGED, board_clients, board_hex,
                                          deliverable, parse_league_id)
from backend.services.packet_service import parse_packet_filename
from backend.services import refused_uploads
from backend.services.processing_service import find_file_case_insensitive
from backend.services.providers import provider_for
from backend.services.providers.base import index_hex

logger = get_logger(context="service_packets")

router = APIRouter()

# How long an identical re-upload counts as a retry of the last one. A route's
# numbering takes months to come back round to the same name; the same name and
# the same bytes within a day is one packet sent twice.
RETRY_WINDOW = timedelta(days=1)

# A client lists each league every minute or two; the League Status view reads
# polls in minutes and hours, so a write more often than this buys nothing.
POLL_WRITE_EVERY = timedelta(minutes=1)


def _record_poll(db: Session, client: Client, league: League, user_agent: Optional[str]) -> None:
    """Note that this client asked for this league's packets, member or not.

    Never allowed to break the poll: a failure here is logged and dropped."""
    try:
        now = utcnow()
        poll = db.get(ClientLeaguePoll, (client.id, league.id))
        if poll is None:
            db.add(ClientLeaguePoll(client_id=client.id, league_id=league.id,
                                    first_poll_at=now, last_poll_at=now,
                                    last_user_agent=(user_agent or None) and user_agent[:100]))
        elif now - poll.last_poll_at >= POLL_WRITE_EVERY:
            poll.last_poll_at = now
            poll.last_user_agent = (user_agent or None) and user_agent[:100]
        else:
            return
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"Could not record {client.client_id}'s poll of league {league.id}: {e}")


async def _read_body(request: Request, max_size: int) -> bytes:
    """The body, refused as soon as it passes max_size: before reading at all
    when Content-Length says so, and while reading when it lies or is absent
    (chunked), so no upload is ever held in memory past the limit."""
    too_big = HTTPException(status_code=413,
                            detail=f"Packet exceeds maximum allowed size of {max_size} bytes")
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid Content-Length")
        if declared > max_size:
            raise too_big
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_size:
            raise too_big
    return bytes(body)


@router.put("/{filename}", response_model=PacketUploadResponse, summary="Upload Packet",
            openapi_extra={"requestBody": {"required": True, "content": BINARY}})
async def upload_packet(
    league_id: str = PathParam(..., pattern=LEAGUE_ID_REGEX),
    filename: str = PathParam(...),
    request: Request = None,
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
):
    """
    Upload a game packet to the hub using PUT with raw body

    **Path Parameters:**
    - `league_id`: League identifier with game type (e.g., "555B" for BRE, "555F" for FE)
    - `filename`: Packet filename (e.g., "555B0201.001")

    **Request Body:** Raw file data (application/octet-stream)

    **Packet Filename Format, BRE and FE:** `<league><game><source><dest>.<seq>`
    - League: 3 digits (e.g., 555)
    - Game: B (BRE) or F (FE)
    - Source: 2-digit hex BBS index (e.g., 02)
    - Dest: 2-digit hex BBS index (e.g., 01)
    - Seq: 3-digit sequence (000-999)

    **Packet Filename Format, Immortal Barons:** `L<league>-<source>-<seq>-<dest>.brp`
    - League: 3 digits (e.g., 555), in a league with game I (555I)
    - Source, Dest: BBS index in base 36 (e.g., 2, 1z); dest 0 is every board
    - Seq: 13-digit zero-padded base-36 sequence

    **Example:** `555B0201.001` = BRE League 555, from BBS 02 to BBS 01, seq 1

    **Authentication:** Requires Bearer token
    """

    # Parse league_id from URL (e.g., "555B" -> ("555", "B"))
    league_number, league_game_type = parse_league_id(league_id)

    # Normalize filename to uppercase (server-side normalization)
    normalized_filename = filename.upper()

    # Block nodelist uploads from clients
    if nodelist_game(normalized_filename):
        raise HTTPException(
            status_code=403,
            detail="Nodelist files cannot be uploaded by clients - they are hub-generated only"
        )

    # Parse and validate filename
    packet_info = parse_packet_filename(normalized_filename)
    if not packet_info:
        raise HTTPException(status_code=400, detail="Invalid filename format")

    # Verify league_id matches filename (BOTH number AND game type)
    if packet_info["league_id"] != league_number:
        raise HTTPException(
            status_code=400,
            detail=f"League number mismatch: filename={packet_info['league_id']}, URL={league_number}",
        )

    if packet_info["game_type"] != league_game_type:
        raise HTTPException(
            status_code=400,
            detail=f"Game type mismatch: filename={packet_info['game_type']}, URL={league_game_type}",
        )

    content = await _read_body(request, get_config().security.max_upload_size_bytes)
    if not content:
        raise HTTPException(status_code=400, detail="Empty request body")

    # Query league by BOTH league_id AND game_type
    league = (
        db.query(League)
        .filter(
            League.league_id == league_number,
            League.game_type == league_game_type,
        )
        .first()
    )

    # Leagues are made in the console. Making one here, for any number a token
    # holder names, only to refuse them as no member of it, left the row behind.
    if not league:
        raise HTTPException(status_code=404, detail=f"League {league_id} not found")
    if not league.is_active:
        # Never processed while disabled, so it would only sit in inbound.
        raise HTTPException(status_code=403, detail=f"League {league_id} is disabled")

    # Check client membership in this league
    membership = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.client_id == client.id,
            LeagueMembership.league_id == league.id,
            LeagueMembership.is_active == True,
        )
        .first()
    )

    if not membership:
        raise HTTPException(
            status_code=403,
            detail=f"Client {client.client_id} is not a member of league {league_id}",
        )

    membership_bbs_hex = board_hex(membership)

    # Verify client is authorized for this source BBS
    if packet_info["source_bbs_index"].upper() != membership_bbs_hex:
        raise HTTPException(
            status_code=403,
            detail=f"Client {client.client_id} BBS ID {membership.bbs_index} (0x{membership_bbs_hex}) cannot upload packets from BBS {packet_info['source_bbs_index']}",
        )

    # Calculate file hash
    file_hash = hashlib.sha256(content).hexdigest()

    # A retry: the connection dropped after the hub had the packet but before
    # the client heard. Writing it again would add a second row (and second
    # sightings) and could rewrite the inbound file mid-run.
    previous = (
        db.query(Packet)
        .filter(Packet.league_id == league.id, Packet.filename == normalized_filename)
        .order_by(Packet.id.desc())
        .first()
    )
    if (previous is not None and previous.checksum == file_hash
            and previous.uploaded_at and previous.uploaded_at >= utcnow() - RETRY_WINDOW):
        logger.info(f"{normalized_filename} from {client.client_id} is a retry of packet {previous.id}")
        return PacketUploadResponse(status="received", filename=normalized_filename,
                                    packet_id=previous.id)

    provider = provider_for(league.game_type)
    if previous is not None and not provider.reuses_names:
        # A name that is one packet for ever (Immortal Barons): the same bytes
        # again is that packet, already here; different bytes are a collision,
        # and neither copy replaces the other.
        if previous.checksum == file_hash:
            return PacketUploadResponse(status="received", filename=normalized_filename,
                                        packet_id=previous.id)
        logger.warning(f"{normalized_filename} from {client.client_id} collides with packet "
                       f"{previous.id}: same name, different bytes")
        # Kept for whoever asks why (#296). Best effort: never raises, and the
        # client gets its 409 whatever happens to the copy. In a thread: it
        # writes files and may wait (a bounded while) on the board's lock
        # behind retention, and neither may hold up the event loop (PR #320 F4).
        # The session goes back first, so waiting holds no pooled connection
        # (F5); nothing was written in it, and only the 409 follows.
        config = get_config()
        data_dir = config.get("server", {}).get("data_dir", "./data")
        keep_args = dict(
            league=league_id, filename=normalized_filename,
            source=packet_info["source_bbs_index"], dest=packet_info["dest_bbs_index"],
            content=content, client=client.client_id, remote=_get_client_ip(request),
            existing_id=previous.id, existing_checksum=previous.checksum,
            existing_size=previous.file_size,
            retention_days=config.processing.retention_days,
            packet_days=config.processing.packet_retention_days)
        db.close()
        await asyncio.to_thread(refused_uploads.keep, data_dir, **keep_args)
        raise HTTPException(
            status_code=409,
            detail=f"The hub already has a different packet named {normalized_filename}",
        )

    # Save file to inbound directory
    data_dir = get_config().get("server", {}).get("data_dir", "./data")
    inbound_dir = Path(data_dir) / "packets" / "inbound"
    inbound_dir.mkdir(parents=True, exist_ok=True)

    filepath = inbound_dir / normalized_filename
    # Whole or not at all: a run claims inbound files by renaming them (#406),
    # and must never take one half written.
    partial = inbound_dir / f".{normalized_filename}.{os.getpid()}.{id(content)}.part"
    try:
        partial.write_bytes(content)
        os.replace(partial, filepath)
    finally:
        partial.unlink(missing_ok=True)     # a failed write leaves nothing (#416 F8)

    # One row per board it goes to (file data stored on disk, not in DB): one
    # for an SR packet, one per board for an Immortal Barons broadcast.
    hub = index_hex(get_config().get("hub.bbs_index") or "01")
    boards = board_clients(db, league.id)
    rows = [
        Packet(
            filename=normalized_filename,
            league_id=league.id,
            source_bbs_index=packet_info["source_bbs_index"],
            dest_bbs_index=dest,
            sequence_number=packet_info["sequence_number"],
            file_size=len(content),
            checksum=file_hash,
            source_client_id=client.id,
            dest_client_id=boards.get(dest.upper()),
        )
        for dest in provider.recipients(db, league, packet_info, hub)
    ]
    # A pending BRE/FE packet grows under its name, so a rewrite carries what
    # the last version held. If that version was queued for a board's last
    # holder, the rewrite is not the new holder's either (#416 F13), as the
    # collector rules for the hub's own game (F3).
    if (provider.reuses_names and previous is not None and len(rows) == 1
            and previous.dest_bbs_index.upper() == rows[0].dest_bbs_index.upper()
            and not previous.is_downloaded and previous.downloaded_at is None
            and previous.dest_client_id != rows[0].dest_client_id):
        rows[0].has_error = True
        rows[0].error_message = QUARANTINED_HANDS_CHANGED
        # No one's: owned by the new holder, the next rewrite would compare
        # that holder with itself and go through (#416 F13, re-review 3).
        rows[0].dest_client_id = None
        logger.warning(f"{normalized_filename} rewrites a packet queued for board "
                       f"{rows[0].dest_bbs_index}'s last holder: quarantined")
    # The newest row stands for the upload, as a retry finds it (`previous`).
    packet = rows[-1]
    db.add_all(rows)
    if client.first_upload_at is None:
        # The onboarding Verify step: this node is really exchanging packets
        client.first_upload_at = utcnow()
    db.commit()

    # Best-effort: an attack that cannot be traced must not fail the upload.
    # Every row: an IB broadcast is one row per board, each its own hop.
    from backend.services.attack_trace import record_safely
    for row in rows:
        record_safely(db, row, content)

    # Trigger processing (fire and forget)
    from backend.services.processing_service import trigger_processing
    trigger_processing()

    return PacketUploadResponse(
        status="received",
        filename=normalized_filename,
        packet_id=packet.id
    )


@router.get("", response_model=PacketListResponse, summary="List Available Packets")
async def list_packets(
    request: Request,
    league_id: str = PathParam(..., pattern=LEAGUE_ID_REGEX),
    unread: bool = Query(False, description="Filter to only unread (not downloaded) packets"),
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
):
    """
    List packets available for download by this client

    **Path Parameters:**
    - `league_id`: League identifier with game type (e.g., "555B" for BRE, "555F" for FE)

    **Query Parameters:**
    - `unread`: Set to `true` to only show packets not yet downloaded (default: false)

    **Returns:** List of packets destined for this client's BBS

    **Authentication:** Requires Bearer token
    """

    # Parse league_id from URL
    league_number, league_game_type = parse_league_id(league_id)

    # Get league
    league = (
        db.query(League)
        .filter(
            League.league_id == league_number,
            League.game_type == league_game_type
        )
        .first()
    )

    if not league:
        return PacketListResponse(packets=[])

    _record_poll(db, client, league, request.headers.get("user-agent"))

    # Get client memberships
    memberships = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.client_id == client.id,
            LeagueMembership.league_id == league.id,
            LeagueMembership.is_active == True,
        )
        .all()
    )

    if not memberships:
        return PacketListResponse(packets=[])

    # Build list of (league_id, bbs_hex) tuples for filtering
    bbs_filters = [(m.league_id, format(m.bbs_index, "02X"))
                   for m in memberships if m.bbs_index is not None]
    if not bbs_filters:
        return PacketListResponse(packets=[])

    # Query packets
    filters = [
        and_(Packet.league_id == lid, Packet.dest_bbs_index == bbs_hex)
        for lid, bbs_hex in bbs_filters
    ]

    # A row is deliverable once processing has put its file in hub outbound;
    # before that a download of it is a 404.
    # Only rows made for this client (#409): a board index can change hands,
    # and what was queued for the last holder is not the new one's.
    query = db.query(Packet).filter(or_(*filters), Packet.processed_at != None,
                                    Packet.dest_client_id == client.id,
                                    deliverable())      # not quarantined (#416 F7)

    if unread:
        query = query.filter(Packet.downloaded_at == None)

    packets = query.order_by(Packet.uploaded_at.desc()).all()

    packet_list = []
    for packet in packets:
        packet_league = db.query(League).filter(League.id == packet.league_id).first()
        packet_list.append(
            PacketInfo(
                filename=packet.filename,
                league=packet_league.league_id,
                game_type=packet_league.game_type,
                source=packet.source_bbs_index,
                dest=packet.dest_bbs_index,
                sequence=packet.sequence_number,
                received_at=packet.uploaded_at,
                retrieved_at=packet.downloaded_at,
                file_size=packet.file_size,
            )
        )

    return PacketListResponse(packets=packet_list)


@router.get("/{filename}", summary="Download Packet", response_class=Response,
            responses={200: {"description": "The packet", "content": BINARY}})
async def download_packet(
    league_id: str = PathParam(..., pattern=LEAGUE_ID_REGEX),
    filename: str = PathParam(...),
    request: Request = None,
    client: Client = Depends(get_current_client),
    db: Session = Depends(get_db),
):
    """
    Download a specific packet file

    **Path Parameters:**
    - `league_id`: League identifier with game type (e.g., "555B" for BRE, "555F" for FE)
    - `filename`: Packet filename (e.g., "555B0102.001")

    **Returns:** Binary packet file

    **Authentication:** Requires Bearer token and authorization for destination BBS
    """

    # Parse league_id from URL
    league_number, league_game_type = parse_league_id(league_id)

    # Normalize filename to uppercase
    normalized_filename = filename.upper()

    # Check if this is a nodelist file
    is_nodelist = nodelist_game(normalized_filename) is not None

    if is_nodelist:
        return await _download_nodelist(
            league_number, league_game_type, normalized_filename,
            client, db, request
        )
    else:
        return await _download_packet(
            league_number, league_game_type, normalized_filename,
            client, db, request
        )


async def _download_nodelist(
    league_number: str, league_game_type: str, filename: str,
    client: Client, db: Session, request: Request
):
    """Handle nodelist download"""
    # Get league
    league = (
        db.query(League)
        .filter(
            League.league_id == league_number,
            League.game_type == league_game_type
        )
        .first()
    )

    if not league:
        raise HTTPException(status_code=404, detail=f"League not found")

    # Check membership
    membership = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.client_id == client.id,
            LeagueMembership.league_id == league.id,
            LeagueMembership.is_active == True,
        )
        .first()
    )

    if not membership:
        raise HTTPException(
            status_code=403,
            detail=f"Client {client.client_id} is not a member of this league",
        )

    # Find nodelist file
    data_dir = get_config().get("server", {}).get("data_dir", "./data")
    game_key = game_for_letter(league_game_type).key
    nodelists_dir = Path(data_dir) / "nodelists" / game_key / league_number

    nodelist_path = find_file_case_insensitive(nodelists_dir, filename)

    if not nodelist_path or not nodelist_path.exists():
        raise HTTPException(status_code=404, detail="Nodelist file not found")

    # Mark as downloaded
    dest_bbs_hex = board_hex(membership)
    nodelist_packet = (
        db.query(Packet)
        .filter(
            Packet.filename == filename,
            Packet.league_id == league.id,
            Packet.dest_bbs_index == dest_bbs_hex,
        )
        .first()
    )

    if nodelist_packet:
        nodelist_packet.downloaded_at = utcnow()
        nodelist_packet.is_downloaded = True
        db.commit()

    logger.info(f"Client {client.client_id} downloading nodelist: {nodelist_path.name}")

    return FileResponse(
        nodelist_path,
        filename=nodelist_path.name,
        media_type="application/octet-stream",
    )


async def _download_packet(
    league_number: str, league_game_type: str, filename: str,
    client: Client, db: Session, request: Request
):
    """Handle regular packet download"""
    # Parse filename
    packet_info = parse_packet_filename(filename)
    if not packet_info:
        raise HTTPException(status_code=400, detail="Invalid filename format")

    # Verify league matches
    if packet_info["league_id"] != league_number:
        raise HTTPException(status_code=400, detail="League number mismatch")

    if packet_info["game_type"] != league_game_type:
        raise HTTPException(status_code=400, detail="Game type mismatch")

    league = (
        db.query(League)
        .filter(League.league_id == league_number, League.game_type == league_game_type)
        .first()
    )
    if not league:
        raise HTTPException(status_code=404, detail="Packet not found")

    # Check membership
    membership = (
        db.query(LeagueMembership)
        .filter(
            LeagueMembership.client_id == client.id,
            LeagueMembership.league_id == league.id,
            LeagueMembership.is_active == True,
        )
        .first()
    )

    if not membership:
        if not db.query(Packet.id).filter(Packet.league_id == league.id,
                                          Packet.filename == filename).first():
            raise HTTPException(status_code=404, detail="Packet not found")
        raise HTTPException(status_code=403, detail="Client is not a member of this league")

    # This board's row for the packet (prioritize undownloaded, newest first).
    # The row says who a packet is for, not the name: an Immortal Barons
    # broadcast is one file, named for destination 0, with a row per board.
    membership_bbs_hex = board_hex(membership)
    packet = (
        db.query(Packet)
        .filter(Packet.league_id == league.id, Packet.filename == filename,
                Packet.dest_bbs_index == membership_bbs_hex,
                Packet.dest_client_id == client.id,     # #409, as in the listing
                Packet.processed_at != None,            # its file is in outbound (#416 F2)
                deliverable())
        .order_by(Packet.is_downloaded.asc(), Packet.uploaded_at.desc())
        .first()
    )

    if not packet:
        if packet_info["dest_bbs_index"].upper() != membership_bbs_hex and db.query(Packet.id).filter(
                Packet.league_id == league.id, Packet.filename == filename).first():
            raise HTTPException(
                status_code=403,
                detail=f"Cannot download packets for BBS {packet_info['dest_bbs_index']} (client BBS ID is {membership.bbs_index}/0x{membership_bbs_hex})",
            )
        raise HTTPException(status_code=404, detail="Packet not found")

    # Find file
    data_dir = get_config().get("server", {}).get("data_dir", "./data")
    filepath = Path(data_dir) / "packets" / "outbound" / filename

    # Outbound files are named, not owned: the name can be reused for another
    # packet (a wrapped sequence, a board that changed hands). Serve only the
    # bytes this row is, read once, so what is checked is what is sent (#416 F2).
    try:
        body = filepath.read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        raise HTTPException(status_code=404, detail="Packet file not found")
    if not packet.checksum or hashlib.sha256(body).hexdigest() != packet.checksum:
        logger.error(f"{filename} in outbound is not the packet row {packet.id} is for; "
                     f"not serving it to {client.client_id}")
        raise HTTPException(status_code=404, detail="Packet file not found")

    # Mark as downloaded
    packet.downloaded_at = utcnow()
    packet.is_downloaded = True
    db.commit()

    return Response(body, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})
