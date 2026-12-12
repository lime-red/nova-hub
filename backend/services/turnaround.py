"""How long each board takes, day by day, for BRE and FE (#185).

IB reports its own round trip (ib_hub_game). BRE and FE do not, but the hub
already holds three measures of it, each per board:

- **journey**: an op, trade deal or attack, from its send reaching the hub to
  its result reaching the hub. That is the real round trip through the target
  board's game, credited to the target (whose game answered). It exists only
  when players are fighting. From traffic_trace and attack_trace.
- **cycle**: the gap between successive Recon Updates from the board reaching
  the hub's game, i.e. how often the board's maintenance actually runs and
  sends. Every run of every board sends one, so this fills the quiet stretches
  that `journey` leaves. From the movements each processing run records
  (ProcessingRunItem), so it starts when those began (Sept 2026 on prod).
- **pickup**: how long a packet waited at the hub before its board downloaded
  it, i.e. how often the board's client polls. From the packets table.

Each comes back as one series per board: per UTC day, the median, the minimum,
the maximum and how many samples, in minutes. A journey, a gap or a pickup is
dated by when it ended.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.models.database import League, Packet, ProcessingRunItem
from backend.services import attack_trace, traffic_trace

MEASURES = {
    "journey": "Op and attack turnaround",
    "cycle": "Game cycle (Recon Update spacing)",
    "pickup": "Pickup delay at the hub",
}
GAMES = ("B", "F")
# Results arrive after their sends: look this much further back for the sends,
# so a result inside the window keeps the send it answers (as traffic.py does).
LOOKBACK = timedelta(days=14)
# A journey or gap longer than this is not a turnaround but a board that was
# off; it would flatten every other line on the chart. Counted, not plotted.
# Normal turnaround is minutes to a day, so 3 days leaves room for a slow
# weekend (lime, 2026-12-12; it was 14).
CEILING = timedelta(days=3)

Sample = Tuple[int, datetime, float]          # board, when it ended, minutes


@dataclass
class Day:
    date: str                                  # YYYY-MM-DD, UTC
    median: float
    min: float
    max: float
    n: int


@dataclass
class Series:
    board: int
    days: List[Day] = field(default_factory=list)
    n: int = 0
    median: Optional[float] = None
    dropped: int = 0                           # samples over CEILING


def _minutes(d: timedelta) -> float:
    return d.total_seconds() / 60


def journey_samples(db: Session, league: League, since: datetime, hub: int) -> List[Sample]:
    hub_hex = f"{hub:02X}"
    out: List[Sample] = []
    for j in traffic_trace.journeys(traffic_trace.events(
            db, hub_hex, league_id=league.id, since=since - LOOKBACK)):
        send, done = j.send, j.result_at_hub
        if j.is_gooie or not j.expects_result or send is None or done is None \
                or send.at_hub is None or done < since or done < send.at_hub:
            continue
        out.append((send.to_planet, done, _minutes(done - send.at_hub)))
    for a in attack_trace.journeys(db, hub_hex, league_id=league.id, since=since - LOOKBACK,
                                   limit=100_000):
        if a.attack_at_hub is None or a.result_at_hub is None or a.result_at_hub < since \
                or a.result_at_hub < a.attack_at_hub:
            continue
        out.append((a.to_planet, a.result_at_hub, _minutes(a.result_at_hub - a.attack_at_hub)))
    # The hub's own game answers in the run that received the send.
    return [s for s in out if s[0] != hub]


def cycle_samples(db: Session, league: League, since: datetime, hub: int) -> List[Sample]:
    rows = (db.query(ProcessingRunItem.src_node, ProcessingRunItem.occurred_at)
            .filter(ProcessingRunItem.league_id == league.id,
                    ProcessingRunItem.item_type == "Recon Update",
                    ProcessingRunItem.direction == "in",
                    ProcessingRunItem.dst_node == hub,
                    ProcessingRunItem.src_node != hub,
                    # Earlier ones too, so the first gap in the window has a
                    # start, even one long enough to count as dropped.
                    ProcessingRunItem.occurred_at >= since - LOOKBACK)
            .distinct().order_by(ProcessingRunItem.src_node, ProcessingRunItem.occurred_at))
    out: List[Sample] = []
    last: Dict[int, datetime] = {}
    for board, at in rows:
        before = last.get(board)
        last[board] = at
        if before is not None and at >= since and at > before:
            out.append((board, at, _minutes(at - before)))
    return out


def pickup_samples(db: Session, league: League, since: datetime, hub: int) -> List[Sample]:
    rows = (db.query(Packet.dest_bbs_index, Packet.processed_at, Packet.downloaded_at)
            .filter(Packet.league_id == league.id,
                    Packet.dest_bbs_index.notin_((f"{hub:02X}", "00")),
                    Packet.downloaded_at >= since,
                    Packet.processed_at.isnot(None)))
    out: List[Sample] = []
    for dest, processed, downloaded in rows:
        try:
            board = int(dest, 16)
        except (TypeError, ValueError):
            continue
        if downloaded >= processed:
            out.append((board, downloaded, _minutes(downloaded - processed)))
    return out


SAMPLERS = {"journey": journey_samples, "cycle": cycle_samples, "pickup": pickup_samples}


def series(samples: List[Sample]) -> List[Series]:
    """One Series per board, by board, each a day at a time."""
    by_board: Dict[int, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    dropped: Dict[int, int] = defaultdict(int)
    ceiling = _minutes(CEILING)
    for board, at, minutes in samples:
        if minutes > ceiling:
            dropped[board] += 1
            continue
        by_board[board][at.strftime("%Y-%m-%d")].append(minutes)
    out = []
    for board in sorted(set(by_board) | set(dropped)):
        days = by_board.get(board, {})
        s = Series(board=board, dropped=dropped.get(board, 0))
        values = []
        for date in sorted(days):
            v = days[date]
            values += v
            s.days.append(Day(date, round(median(v), 1), round(min(v), 1), round(max(v), 1), len(v)))
        s.n = len(values)
        s.median = round(median(values), 1) if values else None
        out.append(s)
    return out


def for_league(db: Session, league: League, measure: str, since: datetime,
               hub: int) -> List[Series]:
    """Raises KeyError for an unknown measure, ValueError for a game without one."""
    sampler = SAMPLERS[measure]
    if league.game_type not in GAMES:
        raise ValueError(f"{league.full_id}: turnaround is measured for BRE and FE only")
    return series(sampler(db, league, since, hub))
