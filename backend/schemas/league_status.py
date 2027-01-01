"""League Status: each BBS's polls, queue and the hub game's view, per league"""

from dataclasses import replace
from datetime import datetime, timezone
from typing import Dict, List, Optional

from pydantic import BaseModel

from backend.services import game_status


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """The database holds naive UTC; say so on the way out."""
    return value.replace(tzinfo=timezone.utc) if value else None


class WaitingPacketInfo(BaseModel):
    filename: str
    processed_at: Optional[datetime] = None


class IgnoredRecord(BaseModel):
    """BRE, FE: one record of an ignored file, as a transcript lists it.
    IB: one section of a refused packet, and how many entries it held."""
    type: str
    src: Optional[int] = None
    dst: Optional[int] = None
    size: Optional[int] = None
    count: Optional[int] = None


class IgnoredPacketInfo(BaseModel):
    """A packet the hub's own game threw away: BRE or FE as a duplicate (#402),
    IB refused, with its reason (#407)."""
    filename: str
    uploaded_at: Optional[datetime] = None
    processed_at: Optional[datetime] = None
    run_id: Optional[int] = None
    duplicate_of: Optional[str] = None  # None: a file from an earlier run
    records: List[IgnoredRecord] = []
    reason: Optional[str] = None        # IB: why its game refused it, in its words
    id: Optional[int] = None            # its packet row: what an admin dismisses (#417)


def _ignored(g: "game_status.GameView") -> List[IgnoredPacketInfo]:
    out = []
    for i in g.ignored:
        records = []
        for r in i.records:
            try:
                records.append(IgnoredRecord(**r))
            except (TypeError, ValueError):
                continue
        out.append(IgnoredPacketInfo(filename=i.filename, uploaded_at=_utc(i.uploaded_at),
                                     processed_at=_utc(i.processed_at), run_id=i.run_id,
                                     duplicate_of=i.duplicate_of, records=records,
                                     reason=i.reason, id=i.packet_id))
    return out


class GameViewInfo(BaseModel):
    """What the hub's copy of the game says about the board, as its players see it"""
    source: str  # "bbsinfo" (BRE, FE) or "timecheck" (IB)
    as_of: Optional[datetime] = None
    heard: bool
    last_heard: Optional[datetime] = None
    version: Optional[str] = None
    hub_version: Optional[str] = None
    routing_missing: Optional[bool] = None
    line: Optional[str] = None  # the BBSINFO line, verbatim
    # BRE, FE where the hub routes mail: routes that skip the hub ("3->6"), and
    # packets the board sent straight to another member lately (#242).
    bypasses: List[str] = []
    direct_packets: int = 0
    direct_newest: Optional[str] = None
    # Immortal Barons only: from the board's packets and the hub's own game.
    ruleset: Optional[str] = None  # the rules fingerprint the board says it plays by
    league_ruleset: Optional[str] = None  # the fingerprint of the rules the hub's game sends
    protocol: Optional[int] = None  # the protocol the board stated with its ruleset
    hub_protocol: Optional[int] = None  # the protocol the hub's game stated with the league's
    min_version: Optional[str] = None  # the league's MinBoardVersion
    notice: Optional[str] = None  # the hub game's last bounce to the board, verbatim
    notice_at: Optional[datetime] = None
    last_accepted: Optional[datetime] = None  # the board's last packet the hub's game took
    held: Dict[str, int] = {}  # why the hub's game holds its packets -> how many
    protocol_held: bool = False  # held for a protocol the hub's build cannot read
    round_trip_days: Optional[float] = None  # the game's average packet round trip
    round_trip_seen: Optional[datetime] = None  # when its last probe came home
    # Its packets the hub's game threw away lately, newest first: BRE and FE
    # as duplicates, IB refused with a reason.
    ignored: List[IgnoredPacketInfo] = []


class LeagueStatusRow(BaseModel):
    """One BBS in one league.

    `state` is the first of game_status.STATES that applies; `state_label` says
    it in words and `state_detail` says why. On a league page a sysop gets
    only the game's view of BBSes they do not own: `restricted` is then true
    and the poll and queue fields are empty.
    """
    league_id: int
    full_id: str  # e.g. "015F"
    league_name: str
    game_type: str
    client_id: int
    bbs_name: str
    member: bool
    bbs_index: Optional[int] = None
    fidonet_address: Optional[str] = None
    restricted: bool = False
    first_poll_at: Optional[datetime] = None
    last_poll_at: Optional[datetime] = None
    user_agent: Optional[str] = None
    last_token_at: Optional[datetime] = None
    last_active_at: Optional[datetime] = None  # last token or last poll of any league
    waiting: Optional[int] = None  # None: the hub's own board, or restricted
    oldest_waiting_at: Optional[datetime] = None
    waiting_packets: List[WaitingPacketInfo] = []
    last_downloaded_at: Optional[datetime] = None
    last_uploaded_at: Optional[datetime] = None
    game: Optional[GameViewInfo] = None
    state: str
    state_label: str
    state_detail: Optional[str] = None

    @classmethod
    def of(cls, s: "game_status.LeagueStatus", restricted: bool = False) -> "LeagueStatusRow":
        g = s.game
        if restricted and g is not None and g.ignored:
            # Which packets the hub's game ignored, and what they held, are
            # packet-level: admin and owner only, like the packets (#402).
            # A view that held nothing but the ignores is no view at all.
            g = replace(g, ignored=[]) if g.as_of is not None else None
            s = replace(s, game=g)
        # An owner's own row names the twin even when it is another board's
        # packet: BRE and FE filenames say only how many packets a route has
        # carried and through whom, which is not private (lime, on #404 F14).
        row = cls(
            league_id=s.league.id,
            full_id=f"{s.league.league_id}{s.league.game_type}",
            league_name=s.league.name,
            game_type=s.league.game_type,
            client_id=s.client.id,
            bbs_name=s.client.bbs_name,
            member=s.member is not None,
            bbs_index=s.member.bbs_index if s.member else None,
            fidonet_address=s.member.fidonet_address if s.member else None,
            game=GameViewInfo(
                source=g.source, as_of=_utc(g.as_of), heard=g.heard,
                last_heard=_utc(g.last_heard), version=g.version, hub_version=g.hub_version,
                routing_missing=g.routing_missing, line=g.line,
                bypasses=g.bypasses, direct_packets=g.direct_packets,
                direct_newest=g.direct_newest,
                ruleset=g.ruleset, league_ruleset=g.league_ruleset,
                protocol=g.protocol, hub_protocol=g.hub_protocol, min_version=g.min_version,
                notice=g.notice, notice_at=_utc(g.notice_at), last_accepted=_utc(g.last_accepted),
                held=g.held, protocol_held=g.protocol_held, round_trip_days=g.round_trip_days,
                round_trip_seen=_utc(g.round_trip_seen), ignored=_ignored(g),
            ) if g else None,
            state=s.state,
            state_label=game_status.STATES[s.state],
            state_detail=s.state_detail,
        )
        if restricted:
            # Only the game's view, which the league's players see in-game anyway.
            row.state, row.state_detail = game_status.game_state(s, s.is_hub)
            row.state_label = game_status.STATES[row.state]
            row.restricted = True
            return row
        row.first_poll_at = _utc(s.poll.first_poll_at) if s.poll else None
        row.last_poll_at = _utc(s.poll.last_poll_at) if s.poll else None
        row.user_agent = (s.poll.last_user_agent if s.poll else None) or s.client.last_user_agent
        row.last_token_at = _utc(s.client.last_seen)
        row.last_active_at = _utc(s.last_active)
        row.waiting = s.waiting
        row.oldest_waiting_at = _utc(s.oldest_waiting_at)
        row.waiting_packets = [WaitingPacketInfo(filename=w.filename, processed_at=_utc(w.processed_at))
                               for w in s.waiting_packets]
        row.last_downloaded_at = _utc(s.last_downloaded_at)
        row.last_uploaded_at = _utc(s.last_uploaded_at)
        return row


class LeagueStatusResponse(BaseModel):
    tracking_since: Optional[datetime] = None  # polls before this went unrecorded
    rows: List[LeagueStatusRow]
