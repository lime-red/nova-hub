"""Utility functions for league ID parsing and validation"""

import re
from typing import Tuple
from fastapi import HTTPException

from backend.services.games import GAME_LETTERS, LEAGUE_ID_REGEX

LEAGUE_ID_PATTERN = re.compile(LEAGUE_ID_REGEX)


def parse_league_id(league_id: str) -> Tuple[str, str]:
    """
    Parse league_id from URL into components.

    Args:
        league_id: Combined league ID (e.g., "555B", "555F", "555I")

    Returns:
        Tuple of (league_number, game_type)
        Example: "555B" -> ("555", "B")

    Raises:
        HTTPException(400): If format is invalid

    Examples:
        >>> parse_league_id("555B")
        ("555", "B")
        >>> parse_league_id("123F")
        ("123", "F")
        >>> parse_league_id("555")  # raises HTTPException
    """
    match = LEAGUE_ID_PATTERN.match(league_id.upper())
    if not match:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid league_id format: '{league_id}'. "
                f"Expected format: <3-digit-number><{'|'.join(GAME_LETTERS)}> (e.g., '555B' for BRE, '555F' for FE, '555I' for IB)"
            )
        )
    return match.groups()


def format_league_id(league_number: str, game_type: str) -> str:
    """
    Format league components into a league_id.

    Args:
        league_number: Three-digit league number (e.g., "555")
        game_type: Single character game type ("B" or "F")

    Returns:
        Formatted league_id (e.g., "555B")

    Examples:
        >>> format_league_id("555", "B")
        "555B"
        >>> format_league_id("123", "F")
        "123F"
    """
    return f"{league_number}{game_type.upper()}"


def validate_league_id_format(league_id: str) -> bool:
    """
    Check if league_id matches expected format without raising exception.

    Args:
        league_id: League ID to validate

    Returns:
        True if valid, False otherwise

    Examples:
        >>> validate_league_id_format("555B")
        True
        >>> validate_league_id_format("555")
        False
    """
    return LEAGUE_ID_PATTERN.match(league_id.upper()) is not None


def board_hex(membership) -> str:
    """A member's board index as packet filenames write it. A membership not
    yet given an index can neither send nor receive."""
    if membership.bbs_index is None:
        raise HTTPException(status_code=403,
                            detail="This membership has no BBS index yet; ask the hub admin")
    return format(membership.bbs_index, "02X")


def board_clients(db, league_id: int) -> dict:
    """{board hex: client id} of the league's active members that have an
    index. A delivery row records who its board was when it was made (#409),
    so whoever holds the index later can't collect it."""
    from backend.models.database import LeagueMembership
    rows = (db.query(LeagueMembership.bbs_index, LeagueMembership.client_id)
            .filter(LeagueMembership.league_id == league_id,
                    LeagueMembership.is_active == True,  # noqa: E712
                    LeagueMembership.bbs_index != None)  # noqa: E711
            .all())
    return {format(index, "02X"): client_id for index, client_id in rows}


# ── deliveries no one can collect (#416 F1, F3, F7) ───────────────────────
#
# A delivery row is quarantined when no board can rightly collect it: its
# holder gave up the board index while it waited, or the hub can't tell who
# it was made for. `has_error` marks it and `error_message` says why. It
# drops out of every board's queue and listing, and retention treats it as
# done with.

QUARANTINED_OWNER_UNKNOWN = "delivery owner unknown: made before #409 recorded it"
QUARANTINED_BOARD_LEFT = "its board's holder gave up the index before collecting it"
QUARANTINED_HANDS_CHANGED = "rewritten after its board changed hands"


def deliverable():
    """The clause for a row that is still someone's to collect."""
    from sqlalchemy import or_
    from backend.models.database import Packet
    return or_(Packet.has_error == False, Packet.has_error == None)  # noqa: E711,E712


def quarantine_deliveries(db, membership, new_index=None, reason=QUARANTINED_BOARD_LEFT) -> int:
    """Before `membership` gives up its board index (removed, or moved to
    `new_index`), quarantine what is still waiting there for it. Nothing
    changes when it keeps the index. Returns the rows quarantined; the
    caller commits."""
    from backend.models.database import Packet
    if membership.bbs_index is None or (membership.is_active and new_index == membership.bbs_index):
        return 0
    return (db.query(Packet)
            .filter(Packet.league_id == membership.league_id,
                    Packet.dest_bbs_index == format(membership.bbs_index, "02X"),
                    Packet.dest_client_id == membership.client_id,
                    Packet.downloaded_at == None,  # noqa: E711
                    deliverable())
            .update({Packet.has_error: True, Packet.error_message: reason},
                    synchronize_session=False))
