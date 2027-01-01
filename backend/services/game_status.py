"""Each BBS's standing in each league: its polls, its queue, and the game's view of it.

Built for the client page's League Status card and the league page's members
table. The case that asked for it (prod, Oct 2026): eots was a member of 015F,
the hub game wrote packets for it every day, and eots never once asked for
them -- its client had only 015B configured. Nothing showed it: clients.last_seen
moves with a token for any league, and the hub's queue is a count nobody reads.

Three sources, none of them new:

- **Polls**, client_league_polls (written by the service API's packet listing):
  when this client last listed this league's packets.
- **The queue**: rows addressed to the board, processed and not downloaded.
  Rows addressed to the hub's own index never get a downloaded_at (the hub's
  game reads them from disk), so the hub's own membership has no queue.
- **The hub game's view**, which is what the board's players see in-game:
  for BRE and FE, the BBSINFO and ROUTEINFO listings the last processing run
  stored (bbsinfo.lst, routes.lst); for IB, which writes neither, the newest
  TimeCheck the board answered in a packet to the hub, and the Version it
  stamped on that packet. Since #117 also the hub's own IB game, which keeps
  what its sysop panel shows (ib_hub_game): whose packets it holds and why,
  the version and rules each board states, and the round trip to it.

The state is the first that applies, most actionable first (STATES).
"""
import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.models.database import (
    Client, ClientLeaguePoll, League, LeagueMembership, Packet, ProcessingRunFile,
)
from backend.services import ib_hub_game, ib_packet
from backend.services.league_utils import deliverable

OFFLINE_AFTER = dt.timedelta(hours=1)        # no token at all
STOPPED_AFTER = dt.timedelta(hours=1)        # no listing of this league
BACKLOG_AFTER = dt.timedelta(days=1)         # oldest waiting packet
SILENT_AFTER = dt.timedelta(days=2)          # the game's last recon from the board
DIRECT_WINDOW = dt.timedelta(days=7)         # direct board-to-board packets counted
# A packet the hub's game threw away as a duplicate (#402): what it held is lost
# to the hub's game for good, so it is shown for as long as direct packets are.
IGNORED_WINDOW = DIRECT_WINDOW
# IB runs its planetary step every few minutes (the docs say 15), and every run
# answers the probes waiting for it, so hours without one mean its maintenance
# is not running. Two days, BRE's figure, hid a board whose maintenance never ran.
IB_SILENT_AFTER = dt.timedelta(hours=3)
WAITING_LISTED = 20                          # packets named in the expandable list
IB_PACKETS_READ = 5                          # newest board->hub packets searched
NOTICE_KEPT = 500                            # characters of an IB bounce shown

# In order: the first that applies is the row's state.
STATES = {
    "not_polling": "Never polled this league",
    "offline": "Client offline",
    "stopped_polling": "Stopped polling this league",
    "backlog": "Packets piling up",
    "held": "Hub is holding its packets",
    "below_min": "Below the league's minimum version",
    "packet_ignored": "Hub game ignored a packet from it",
    "packet_refused": "Hub game refused a packet from it",
    "game_silent": "Hub game has not heard from it",
    "rules_pending": "Updated; waiting for the hub's next packet",
    "other_rules": "Ruleset differs from the league's",
    "routes_around_hub": "Sends mail around the hub",
    "out_of_date": "Game version differs from the hub's",
    "ok": "OK",
    "not_member": "Polls a league it is not a member of",
}

# States that need no one's attention: the clients list doesn't count them as
# issues, and member_watch logs no warning for them (#344).
NON_WARNING_STATES = frozenset({"ok", "rules_pending"})

# "  1) Nova Hub                           10/31/2026  00:36:31      v1.06"
_BBSINFO_SEEN = re.compile(
    r"^\s*(\d+)\)\s+(.*?)\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}:\d{2})\s+(\S+)\s*$")
# "  3) No Recons Recieved" (sic)
_BBSINFO_NONE = re.compile(r"^\s*(\d+)\)\s+No Recons? Rec(?:ie|ei)ved", re.I)
_ROUTES_HEAD = re.compile(r"Routing Paths of BBS #\s*(\d+)", re.I)
_ROUTES_MISSING = re.compile(r"Information missing for BBS #\s*(\d+)", re.I)
# "To BBS #6: 3->1->6"
_ROUTES_PATH = re.compile(r"To BBS #\s*(\d+):\s*(\d+(?:\s*->\s*\d+)*)", re.I)


@dataclass
class BoardLine:
    """One BBSINFO line: the game's last recon from the board, in hub-local time."""
    index: int
    name: Optional[str] = None
    last_recon: Optional[dt.datetime] = None      # naive UTC
    version: Optional[str] = None


_DAY_ZERO = re.compile(r"^(\d{2})/00/(\d{4}) ")


def _local_to_utc(text: str) -> Optional[dt.datetime]:
    """The game writes hub-local time; the database is naive UTC.

    On 31 Dec 2026 BRE and FE both wrote "01/00/2027" (#363): day 00 of a
    month, the day before its first. Read it as that, or every board's recon
    goes unread and the whole league shows as unheard for the day.
    """
    m = _DAY_ZERO.match(text)
    try:
        if m:
            local = dt.datetime.strptime(f"{m.group(1)}/01/{m.group(2)} {text[m.end():]}",
                                         "%m/%d/%Y %H:%M:%S") - dt.timedelta(days=1)
        else:
            local = dt.datetime.strptime(text, "%m/%d/%Y %H:%M:%S")
    except (ValueError, OverflowError):  # day 00 of January in year 1 (#385)
        return None
    return local.astimezone(dt.timezone.utc).replace(tzinfo=None)


def parse_bbsinfo(text: str) -> Dict[int, BoardLine]:
    out: Dict[int, BoardLine] = {}
    for line in (text or "").splitlines():
        m = _BBSINFO_SEEN.match(line)
        if m:
            idx = int(m.group(1))
            out[idx] = BoardLine(idx, m.group(2).strip() or None,
                                 _local_to_utc(f"{m.group(3)} {m.group(4)}"), m.group(5))
            continue
        m = _BBSINFO_NONE.match(line)
        if m:
            out[int(m.group(1))] = BoardLine(int(m.group(1)))
    return out


def parse_routes(text: str) -> Dict[int, bool]:
    """Board index -> whether the game has its routing (False: "Information missing")."""
    out: Dict[int, bool] = {}
    for line in (text or "").splitlines():
        m = _ROUTES_HEAD.search(line)
        if m:
            out.setdefault(int(m.group(1)), True)
            continue
        m = _ROUTES_MISSING.search(line)
        if m:
            out[int(m.group(1))] = False
    return out


def parse_route_paths(text: str) -> Dict[int, Dict[int, List[int]]]:
    """Board index -> destination -> the path the game says its mail takes.

    ROUTEINFO lists each board's routing as that board reported it, so a board
    whose own nodes file or route.cfg sends mail straight to another member
    shows here as "3->6" where every other board says "2->1->6" (#242).
    """
    out: Dict[int, Dict[int, List[int]]] = {}
    board = None
    for line in (text or "").splitlines():
        m = _ROUTES_HEAD.search(line)
        if m:
            board = int(m.group(1))
            out.setdefault(board, {})
            continue
        m = _ROUTES_PATH.search(line)
        if m and board is not None:
            out[board][int(m.group(1))] = [int(n) for n in re.split(r"\s*->\s*", m.group(2))]
    return out


def bypasses(paths: Dict[int, List[int]], hub_index: int) -> List[str]:
    """A board's routes to other members that do not pass through the hub."""
    return ["->".join(str(n) for n in path) for dest, path in sorted(paths.items())
            if dest != hub_index and hub_index not in path]


@dataclass
class GameView:
    """What the hub's copy of the game says about the board."""
    source: str                                   # "bbsinfo" or "timecheck"
    as_of: Optional[dt.datetime] = None           # when the hub learned it
    heard: bool = False                           # any recon / TimeCheck at all
    last_heard: Optional[dt.datetime] = None
    version: Optional[str] = None
    hub_version: Optional[str] = None
    routing_missing: Optional[bool] = None        # None: no routes listing (IB)
    # Where the hub routes mail (League.hub_routes_mail): the board's routes
    # that skip the hub, per ROUTEINFO, and the packets it sent straight to
    # another member within DIRECT_WINDOW (#242).
    bypasses: List[str] = field(default_factory=list)
    direct_packets: int = 0
    direct_newest: Optional[str] = None
    line: Optional[str] = None                    # the BBSINFO line, verbatim
    # IB only, from the board's packets and the hub's game (ib_hub_game).
    ruleset: Optional[str] = None                 # the rules the board says it plays
    league_ruleset: Optional[str] = None          # the rules the hub's game sends
    # The protocol each side stated alongside its ruleset. A fingerprint is
    # computed per protocol, so two sides on different protocols can differ
    # with identical settings (#344). None: the packet didn't say.
    protocol: Optional[int] = None
    hub_protocol: Optional[int] = None
    min_version: Optional[str] = None             # the league's MinBoardVersion
    notice: Optional[str] = None                  # the hub game's last bounce to it
    notice_at: Optional[dt.datetime] = None
    last_accepted: Optional[dt.datetime] = None   # its last packet the game took
    held: Dict[str, int] = field(default_factory=dict)   # reason -> held files
    protocol_held: bool = False
    round_trip_days: Optional[float] = None
    round_trip_seen: Optional[dt.datetime] = None
    # The board's packets the hub's game threw away within IGNORED_WINDOW,
    # newest first: BRE and FE as duplicates (game_ignored, #402), IB refused
    # with a reason (game_refused, #407).
    ignored: List["IgnoredPacket"] = field(default_factory=list)


@dataclass
class IgnoredPacket:
    filename: str
    uploaded_at: Optional[dt.datetime]
    processed_at: Optional[dt.datetime]
    run_id: Optional[int]
    duplicate_of: Optional[str]           # None: a file from an earlier run
    records: List[dict] = field(default_factory=list)   # [{type, src, dst, size}]
    reason: Optional[str] = None          # IB: why its game refused it, in its words
    source_client_id: Optional[int] = None   # who uploaded it; never sent out
    packet_id: Optional[int] = None          # its row, for an admin to dismiss (#417)


@dataclass
class WaitingPacket:
    filename: str
    processed_at: Optional[dt.datetime]


@dataclass
class LeagueStatus:
    league: League
    member: Optional[LeagueMembership]
    client: Client
    poll: Optional[ClientLeaguePoll] = None
    waiting: Optional[int] = None                 # None: the hub's own board
    oldest_waiting_at: Optional[dt.datetime] = None
    waiting_packets: List[WaitingPacket] = field(default_factory=list)
    last_downloaded_at: Optional[dt.datetime] = None
    last_uploaded_at: Optional[dt.datetime] = None
    game: Optional[GameView] = None
    # Its last token or its last poll of any league, whichever is later: a
    # client keeps its token for hours (SJ and Eclipse on prod, Oct 2026), so
    # clients.last_seen alone calls a board polling every two minutes offline.
    last_active: Optional[dt.datetime] = None
    is_hub: bool = False
    state: str = "ok"
    state_detail: Optional[str] = None


def _hex(index: Optional[int]) -> Optional[str]:
    return format(index, "02X") if index is not None else None


def hub_index_from(config: dict) -> int:
    """[hub] bbs_index, the hub's node number, read as the nodelist generator
    reads it: decimal, so "10" is node 10 (packet names write it as 0A). It was
    read as hex here, which took a hub on 10 for node 16 (#378)."""
    try:
        return int(str((config.get("hub") or {}).get("bbs_index", "01")), 10)
    except ValueError:
        return 1


def tracking_since(db: Session) -> Optional[dt.datetime]:
    """The first poll ever recorded: polls before it went unrecorded."""
    return db.query(func.min(ClientLeaguePoll.first_poll_at)).scalar()


# ── the hub game's view ───────────────────────────────────────────────────

def _latest_listings(db: Session, league_ids: List[int]) -> Dict[Tuple[int, str], ProcessingRunFile]:
    """Each league's newest BBSINFO and ROUTEINFO that still has its body.

    One statement per league, so a run committing both listings is seen
    either whole or not at all: two statements could straddle the commit and
    pair the new ROUTEINFO with no BBSINFO. Each listing is a newest-first
    lookup through ix_processing_run_files_league_type that reads the newest
    row or two. A MAX(id) ... GROUP BY read every file the league had,
    bodies and all, and took 1.7 s on prod (#363).
    """
    F = ProcessingRunFile

    def newest(league_id: int, file_type: str):
        return (db.query(F.id)
                .filter(F.league_id == league_id, F.file_type == file_type,
                        F.file_data != None)
                .order_by(F.id.desc()).limit(1)
                .scalar_subquery())

    out = {}
    for league_id in league_ids:
        for row in db.query(F).filter((F.id == newest(league_id, "bbsinfo"))
                                      | (F.id == newest(league_id, "routes"))):
            out[(league_id, row.file_type)] = row
    return out


def _sr_view(listings, league: League, index: int, hub_index: int) -> Optional[GameView]:
    info = listings.get((league.id, "bbsinfo"))
    routes = listings.get((league.id, "routes"))
    if info is None and routes is None:
        return None
    view = GameView(source="bbsinfo", as_of=(info or routes).created_at)
    if info is not None:
        boards = parse_bbsinfo(info.file_data)
        hub = boards.get(hub_index)
        view.hub_version = hub.version if hub else None
        board = boards.get(index)
        if board is not None:
            view.heard = board.last_recon is not None
            view.last_heard = board.last_recon
            view.version = board.version
        view.line = next((ln.rstrip() for ln in info.file_data.splitlines()
                          if re.match(rf"^\s*{index}\)", ln)), None)
    if routes is not None:
        known = parse_routes(routes.file_data)
        if index in known:
            view.routing_missing = not known[index]
        if league.hub_routes_mail is not False and index != hub_index:
            view.bypasses = bypasses(parse_route_paths(routes.file_data).get(index, {}), hub_index)
    return view


def _fill_direct(db: Session, league: League, view: GameView, board: str, hub: str) -> None:
    """Packets the board addressed straight to another member, lately.

    Nodelists are queued from source "00" and are not the board's mail.
    """
    if league.hub_routes_mail is False:
        return
    direct = (db.query(Packet)
              .filter(Packet.league_id == league.id, Packet.source_bbs_index == board,
                      Packet.dest_bbs_index.notin_((hub, "00")),
                      Packet.uploaded_at >= utcnow() - DIRECT_WINDOW))
    view.direct_packets = direct.count()
    if view.direct_packets:
        view.direct_newest = direct.order_by(Packet.id.desc()).first().filename


def _stored_json(packet: Packet, data_dir: Optional[Path]) -> Optional[dict]:
    """The packet as the hub holds it, checked against the row's checksum."""
    copies = [packet.file_data] if packet.file_data else []
    if data_dir:
        for sub in ("processed", "outbound", "inbound"):
            f = data_dir / "packets" / sub / packet.filename
            try:
                copies.append(f.read_bytes())
            except OSError:
                continue
    for content in copies:
        if isinstance(content, str):
            content = content.encode()
        if packet.checksum and hashlib.sha256(content).hexdigest() != packet.checksum:
            continue
        try:
            return ib_packet.parse(content)
        except ib_packet.PacketFormatError:
            continue
    return None


def _sent(item: dict) -> Optional[dt.datetime]:
    try:
        return (dt.datetime.fromisoformat(str(item.get("Sent")).replace("Z", "+00:00"))
                .astimezone(dt.timezone.utc).replace(tzinfo=None))
    except ValueError:
        return None


def _ib_view(db: Session, league: League, board: str, hub: str,
             data_dir: Optional[Path], hub_game: Optional["ib_hub_game.HubGame"]) -> GameView:
    view = GameView(source="timecheck")
    ruleset_at = None             # when the packet that stated view.ruleset came in
    from_board = (db.query(Packet)
                  .filter(Packet.league_id == league.id, Packet.source_bbs_index == board,
                          Packet.dest_bbs_index == hub,
                          # a dismissed packet says nothing of the board (#420 F3)
                          Packet.game_ignore_dismissed_at.is_(None))
                  .order_by(Packet.id.desc()).limit(IB_PACKETS_READ).all())
    for packet in from_board:
        p = _stored_json(packet, data_dir)
        if p is None:
            continue
        name = p.get("FromBoard")
        # The newest ruleset and the protocol stated with it: a packet may
        # carry either a TimeCheck or a ruleset without the other, so the
        # search goes on past the newest reply until both are found.
        if view.ruleset is None and ib_packet._str(p.get("Ruleset")):
            view.ruleset = ib_packet._str(p.get("Ruleset"))
            view.protocol = ib_packet._int(p.get("Protocol"))
            ruleset_at = packet.uploaded_at
        if view.heard:
            if view.ruleset:
                break
            continue
        # Two kinds of TimeCheck show the board's game ran: a probe of its own
        # (From is the board; Sent is its own clock, so the moment it ran), and
        # its echo of a probe sent to it (To is the board; Sent is the prober's
        # clock, so the packet's arrival is the nearest the hub knows, and is
        # used only when the packet has no probe of its own). A board whose
        # recent packets carry only echoes was answering all along (prod 015I,
        # Nov 2026: The Eclipse sent echoes and no probes).
        checks = ib_packet._items(p, "TimeChecks")
        replies = [s for s in (_sent(i) for i in checks if i.get("From") == name) if s]
        if not replies and packet.uploaded_at and any(
                i.get("To") == name and i.get("From") != name for i in checks):
            replies = [packet.uploaded_at]
        if view.version is None:
            view.version = ib_packet._str(p.get("Version"))
            view.as_of = packet.uploaded_at
        if replies:
            view.heard = True
            view.last_heard = max(replies)
            view.as_of = packet.uploaded_at
            if view.ruleset:
                break
    to_board = (db.query(Packet)
                .filter(Packet.league_id == league.id, Packet.source_bbs_index == hub)
                .order_by(Packet.id.desc()).limit(IB_PACKETS_READ).all())
    for packet in to_board:
        p = _stored_json(packet, data_dir)
        if p is None:
            continue
        view.hub_version = view.hub_version or ib_packet._str(p.get("Version"))
        if view.league_ruleset is None:
            view.league_ruleset = ib_packet._str(p.get("Ruleset"))
            if view.league_ruleset:
                view.hub_protocol = ib_packet._int(p.get("Protocol"))
        if view.hub_version and view.league_ruleset:
            break
    # A bounce: the hub's game refused the board's packet and said why, to it.
    bounced = (db.query(Packet)
               .filter(Packet.league_id == league.id, Packet.source_bbs_index == hub,
                       Packet.dest_bbs_index == board)
               .order_by(Packet.id.desc()).limit(IB_PACKETS_READ).all())
    for packet in bounced:
        p = _stored_json(packet, data_dir)
        if p is not None and p.get("Notice"):
            view.notice = str(p["Notice"]).strip()[:NOTICE_KEPT] or None
            view.notice_at = packet.processed_at or packet.uploaded_at
            break
    if hub_game is not None:
        view.min_version = hub_game.min_board_version
        if not view.league_ruleset and hub_game.ruleset:
            # The world keeps the fingerprint but not the protocol it was
            # computed under, so that stays unknown.
            view.league_ruleset = hub_game.ruleset
            view.hub_protocol = None
        b = hub_game.board_at(int(board, 16))
        if b is not None:
            view.last_accepted = b.last_packet
            view.version = view.version or b.version
            # The hub game's own record replaces the packets' unless it is
            # older than the packet that stated the ruleset (an upload the
            # game hasn't processed yet). Its protocol is unknown.
            world_is_older = (ruleset_at is not None and hub_game.saved is not None
                              and hub_game.saved < ruleset_at)
            if b.ruleset and b.ruleset != view.ruleset and not world_is_older:
                view.ruleset, view.protocol = b.ruleset, None
            view.held = dict(b.held)
            view.protocol_held = b.protocol_held
            view.round_trip_days = b.round_trip_days
            view.round_trip_seen = b.round_trip_seen
            # The hub game's own record of the last probe the board answered:
            # it survives the board's packets falling outside the newest few.
            if b.round_trip_seen and (view.last_heard is None
                                      or b.round_trip_seen > view.last_heard):
                view.heard = True
                view.last_heard = b.round_trip_seen
        # Bounced since: the board has been heard since and the notice is stale.
        if view.notice and view.notice_at and view.last_accepted \
                and view.last_accepted > view.notice_at and not view.held:
            view.notice = view.notice_at = None
    return view


# ── the queue ─────────────────────────────────────────────────────────────

def _fill_queue(db: Session, s: LeagueStatus, board: str) -> None:
    waiting = (db.query(Packet)
               .filter(Packet.league_id == s.league.id, Packet.dest_bbs_index == board,
                       Packet.processed_at != None, Packet.downloaded_at == None,
                       # what this board can collect: its own, not quarantined (#416 F7)
                       Packet.dest_client_id == s.client.id, deliverable()))
    # The rows first, and the count only past what they list: one read for
    # the usual short queue, and no count that the rows can fall short of
    # when a download commits in between (#363).
    rows = waiting.order_by(Packet.processed_at.asc()).limit(WAITING_LISTED).all()
    s.waiting = len(rows) if len(rows) < WAITING_LISTED else max(waiting.count(), len(rows))
    if rows:
        s.oldest_waiting_at = rows[0].processed_at
        s.waiting_packets = [WaitingPacket(r.filename, r.processed_at) for r in rows]
    s.last_downloaded_at = (db.query(func.max(Packet.downloaded_at))
                            .filter(Packet.league_id == s.league.id,
                                    Packet.dest_bbs_index == board).scalar())


def _fill_uploaded(db: Session, s: LeagueStatus, board: str) -> None:
    s.last_uploaded_at = (db.query(func.max(Packet.uploaded_at))
                          .filter(Packet.league_id == s.league.id,
                                  Packet.source_bbs_index == board).scalar())


# ── the state ─────────────────────────────────────────────────────────────

def _ago(when: dt.datetime, now: dt.datetime) -> str:
    secs = int((now - when).total_seconds())
    if secs < 3600:
        return f"{secs // 60} min"
    if secs < 2 * 86400:
        return f"{secs // 3600} h"
    return f"{secs // 86400} days"


def _state(s: LeagueStatus, now: dt.datetime, since: Optional[dt.datetime],
           is_hub: bool) -> Tuple[str, Optional[str]]:
    if s.member is None:
        return "not_member", None
    if not is_hub:
        if s.poll is None:
            return "not_polling", (f"no poll since tracking began {since:%Y-%m-%d %H:%M} UTC"
                                   if since else "no poll recorded yet")
        last_seen = s.last_active
        if last_seen is None or now - last_seen > OFFLINE_AFTER:
            return "offline", (f"last heard from {_ago(last_seen, now)} ago" if last_seen
                               else "never signed in")
        if now - s.poll.last_poll_at > STOPPED_AFTER:
            return "stopped_polling", f"last poll {_ago(s.poll.last_poll_at, now)} ago"
        if s.oldest_waiting_at and now - s.oldest_waiting_at > BACKLOG_AFTER:
            return "backlog", (f"{s.waiting} waiting, oldest "
                               f"{_ago(s.oldest_waiting_at, now)}")
    return game_state(s, is_hub)


def refused_detail(g: GameView) -> str:
    """The newest refused packet and what IB said of it."""
    newest = next(i for i in g.ignored if i.reason)
    text = (f"{newest.filename} was refused"
            + (f" {newest.processed_at:%Y-%m-%d %H:%M} UTC" if newest.processed_at else "")
            + f": {newest.reason}")
    if len(g.ignored) > 1:
        text += f" And {len(g.ignored) - 1} more in {IGNORED_WINDOW.days} days."
    first = min((i.processed_at for i in g.ignored
                 if i.reason == newest.reason and i.processed_at), default=None)
    if first and first != newest.processed_at:
        text += f" First refused for this {first:%Y-%m-%d %H:%M} UTC (looking back {IGNORED_WINDOW.days} days)."
    if 'named its board "' in newest.reason:
        text += (" The board's own configuration must name it exactly as the roster does:"
                 " change the name there, or change it back in the hub.")
    return text


def ignored_detail(g: GameView) -> str:
    """The newest ignored packet, what it held, and what it was taken for."""
    if g.ignored[0].reason:
        return refused_detail(g)
    newest = g.ignored[0]
    kinds = list(dict.fromkeys(r.get("type") for r in newest.records if r.get("type")))
    text = (f"{newest.filename}" + (f" ({', '.join(kinds)})" if kinds else "")
            + " was ignored as a duplicate of "
            + (newest.duplicate_of or "a file it had already read")
            + (f" {newest.processed_at:%Y-%m-%d %H:%M} UTC" if newest.processed_at else ""))
    if len(g.ignored) > 1:
        text += f", and {len(g.ignored) - 1} more in {IGNORED_WINDOW.days} days"
    if g.routing_missing:
        text += "; routing information missing"
    return text


def game_state(s: LeagueStatus, is_hub: bool) -> Tuple[str, Optional[str]]:
    """The state from the game's view alone: what anyone in the league may see."""
    g = s.game
    if g is not None and not is_hub and g.source == "timecheck":
        if g.protocol_held or g.held:
            held = ", ".join(f"{n} for {r}" for r, n in sorted(g.held.items()))
            return "held", (("its packets use a format the hub's copy of the game cannot read; "
                             if g.protocol_held else "") + (held or "")
                            + (f". It was told: {g.notice}" if g.notice else ""))
        if ib_hub_game.below(g.version, g.min_version):
            return "below_min", f"{g.version}, league requires {g.min_version}"
    if g is not None and not is_hub and g.ignored:
        return ("packet_refused" if g.ignored[0].reason else "packet_ignored"), ignored_detail(g)
    if g is not None and not is_hub:
        if not g.heard:
            return "game_silent", ("no recons received" if g.source == "bbsinfo"
                                   else "no TimeCheck answered")
        # BBSINFO is as of the last run, so measure from it: a hub that has not
        # run is not the board's fault. A TimeCheck answer is as of the packet
        # that carried it, so measure from now.
        ref = g.as_of if g.source == "bbsinfo" else utcnow()
        silent_after = SILENT_AFTER if g.source == "bbsinfo" else IB_SILENT_AFTER
        if g.last_heard and ref and ref - g.last_heard > silent_after:
            return "game_silent", (f"last heard {_ago(g.last_heard, ref)} "
                                   + ("before the last run" if g.source == "bbsinfo" else "ago"))
        if g.routing_missing:
            return "game_silent", "routing information missing"
        if g.bypasses or g.direct_packets:
            why = []
            if g.bypasses:
                why.append("ROUTEINFO " + ", ".join(g.bypasses))
            if g.direct_packets:
                why.append(f"{g.direct_packets} packet(s) sent direct in "
                           f"{DIRECT_WINDOW.days} days, newest {g.direct_newest}")
            return "routes_around_hub", "; ".join(why)
    if g is not None and g.source == "timecheck":
        # IB boards may run any version from the league's minimum up, so a
        # version unlike the hub's is not a fault; rules unlike the league's are.
        if not is_hub and g.ruleset and g.league_ruleset:
            told = f". It was told: {g.notice}" if g.notice else ""
            # Fingerprints from different protocols are not comparable, equal
            # or not: right after a game update the two sides differ with the
            # same settings.
            if g.protocol is not None and g.hub_protocol is not None \
                    and g.protocol != g.hub_protocol:
                return "rules_pending", (f"board states protocol {g.protocol}, the hub's last "
                                         f"packet protocol {g.hub_protocol}; the rulesets are "
                                         f"compared once both state the same one" + told)
            if g.ruleset == g.league_ruleset:
                return "ok", None
            return "other_rules", (f"board's ruleset {g.ruleset}, league's {g.league_ruleset}. "
                                   "Normal for a short time after a game update or a rules "
                                   "change" + told)
        return "ok", None
    if g is not None and g.version and g.hub_version and g.version != g.hub_version:
        return "out_of_date", f"{g.version}, hub {g.hub_version}"
    return "ok", None


# ── assembly ──────────────────────────────────────────────────────────────

def hub_ib_stated(db: Session, league: League, hub: str, data_dir: Optional[Path]):
    """The rules fingerprint and protocol the hub's game last stated."""
    for packet in (db.query(Packet)
                   .filter(Packet.league_id == league.id, Packet.source_bbs_index == hub)
                   .order_by(Packet.id.desc()).limit(IB_PACKETS_READ).all()):
        p = _stored_json(packet, data_dir)
        if p is not None and p.get("Ruleset"):
            return ib_packet._str(p.get("Ruleset")), ib_packet._int(p.get("Protocol"))
    return None, None


def _ignored(db: Session, league_ids: List[int], now: dt.datetime
             ) -> Dict[Tuple[int, str], List[IgnoredPacket]]:
    """(league id, board) -> its packets the hub's game ignored lately, newest
    ignore first, timed from the run that ignored them (a packet can wait days
    for its game). One read for every row: few packets are ever marked."""
    from backend.services.game_ignored import records_of
    out: Dict[Tuple[int, str], List[IgnoredPacket]] = {}
    if not league_ids:
        return out
    rows = (db.query(Packet)
            .filter(Packet.league_id.in_(league_ids), Packet.game_ignored_run_id != None,
                    Packet.game_ignore_dismissed_at == None,   # an admin let it go (#417)
                    Packet.processed_at >= now - IGNORED_WINDOW)
            .order_by(Packet.processed_at.desc(), Packet.id.desc()).all())
    for p in rows:
        out.setdefault((p.league_id, p.source_bbs_index), []).append(IgnoredPacket(
            p.filename, p.uploaded_at, p.processed_at, p.game_ignored_run_id,
            p.game_duplicate_of, records_of(p), p.game_ignored_reason, p.source_client_id,
            p.id))
    return out


def _theirs(lost: List[IgnoredPacket], client: Client) -> List[IgnoredPacket]:
    """Only what this board uploaded: a node can pass to another board within
    the window, and the one before's packets are not the new one's (#408 F1)."""
    return [i for i in lost if i.source_client_id == client.id]


def hub_games(db: Session, leagues, hub: str, data_dir: Optional[Path],
              config: Optional[dict]) -> Dict[int, "ib_hub_game.HubGame"]:
    """league id -> the hub's IB game, for each IB league that has one."""
    out = {}
    for league in leagues:
        if league.game_type != "I" or not config:
            continue
        ruleset, protocol = hub_ib_stated(db, league, hub, data_dir)
        game = ib_hub_game.for_league(config, league, ruleset, protocol)
        if game is not None:
            out[league.id] = game
    return out


def statuses(db: Session, pairs: List[Tuple[Client, League, Optional[LeagueMembership]]],
             hub_index: int, data_dir: Optional[Path] = None,
             config: Optional[dict] = None) -> List[LeagueStatus]:
    """A LeagueStatus per (client, league, membership-or-None)."""
    now = utcnow()
    since = tracking_since(db)
    hub = _hex(hub_index)
    games = hub_games(db, {l.id: l for _, l, _ in pairs}.values(), hub, data_dir, config)
    listings = _latest_listings(db, sorted({l.id for _, l, _ in pairs if l.game_type != "I"}))
    ignored = _ignored(db, sorted({l.id for _, l, _ in pairs}), now)
    last_polls = dict(db.query(ClientLeaguePoll.client_id, func.max(ClientLeaguePoll.last_poll_at))
                      .filter(ClientLeaguePoll.client_id.in_({c.id for c, _, _ in pairs}))
                      .group_by(ClientLeaguePoll.client_id).all())
    out = []
    for client, league, member in pairs:
        s = LeagueStatus(league=league, member=member, client=client,
                         poll=db.get(ClientLeaguePoll, (client.id, league.id)),
                         last_active=max(filter(None, (client.last_seen, last_polls.get(client.id))),
                                         default=None))
        index = member.bbs_index if member else None
        board = _hex(index)
        is_hub = s.is_hub = board == hub
        if board is not None:
            if not is_hub:
                _fill_queue(db, s, board)
            _fill_uploaded(db, s, board)
            if league.game_type == "I":
                s.game = _ib_view(db, league, board, hub, data_dir, games.get(league.id))
                lost = [] if is_hub else _theirs(ignored.get((league.id, board), []), client)
                if s.game is None and lost:
                    s.game = GameView(source="timecheck")
                if s.game is not None:
                    s.game.ignored = lost
            else:
                s.game = _sr_view(listings, league, index, hub_index)
                if not is_hub:
                    lost = _theirs(ignored.get((league.id, board), []), client)
                    # An ignore is known from the run even when the run got
                    # no BBSINFO or ROUTEINFO stored (#402 F12).
                    if s.game is None and lost:
                        s.game = GameView(source="bbsinfo")
                    if s.game is not None:
                        _fill_direct(db, league, s.game, board, hub)
                        s.game.ignored = lost
        s.state, s.state_detail = _state(s, now, since, is_hub)
        out.append(s)
    return out


def _client_pairs(db: Session, client: Client):
    """Every league the client is an active member of, then any it polls without being one."""
    members = (db.query(LeagueMembership)
               .filter(LeagueMembership.client_id == client.id, LeagueMembership.is_active == True)
               .all())
    pairs = [(client, m.league, m) for m in members if m.league is not None]
    seen = {m.league_id for m in members}
    for poll in db.query(ClientLeaguePoll).filter(ClientLeaguePoll.client_id == client.id):
        if poll.league_id not in seen:
            league = db.get(League, poll.league_id)
            if league is not None:
                pairs.append((client, league, None))
    pairs.sort(key=lambda p: (p[2] is None, p[1].league_id, p[1].game_type))
    return pairs


def for_client(db: Session, client: Client, hub_index: int,
               data_dir: Optional[Path] = None, config: Optional[dict] = None
               ) -> List[LeagueStatus]:
    """Every league the client is an active member of, then any it polls without being one."""
    return statuses(db, _client_pairs(db, client), hub_index, data_dir, config)


def for_clients(db: Session, clients: List[Client], hub_index: int,
                data_dir: Optional[Path] = None, config: Optional[dict] = None
                ) -> Dict[int, List[LeagueStatus]]:
    """client id -> for_client(), in one pass: the listings and the hub's IB
    games are read once for the lot, not once per client (#363)."""
    pairs = [p for c in clients for p in _client_pairs(db, c)]
    out: Dict[int, List[LeagueStatus]] = {c.id: [] for c in clients}
    for s in statuses(db, pairs, hub_index, data_dir, config):
        out[s.client.id].append(s)
    return out


def for_league(db: Session, league: League, hub_index: int,
               data_dir: Optional[Path] = None, config: Optional[dict] = None
               ) -> List[LeagueStatus]:
    """Every active member of the league, by BBS index."""
    members = (db.query(LeagueMembership)
               .filter(LeagueMembership.league_id == league.id, LeagueMembership.is_active == True)
               .all())
    pairs = [(m.client, league, m) for m in members if m.client is not None]
    pairs.sort(key=lambda p: (p[2].bbs_index is None, p[2].bbs_index or 0))
    return statuses(db, pairs, hub_index, data_dir, config)
