"""Turnaround per board, day by day, for BRE and FE leagues (#185)"""

from typing import List, Optional

from pydantic import BaseModel


class TurnaroundDay(BaseModel):
    date: str  # YYYY-MM-DD, UTC: the day the journey, gap or pickup ended
    median: float  # minutes
    min: float
    max: float
    n: int


class TurnaroundSeries(BaseModel):
    bbs_index: int
    bbs_name: Optional[str] = None
    n: int  # samples plotted
    median: Optional[float] = None  # over the whole window, minutes
    dropped: int = 0  # samples over the ceiling, not plotted
    days: List[TurnaroundDay] = []


class TurnaroundResponse(BaseModel):
    """`measure`: journey (op/attack send to result, per target board), cycle
    (gap between a board's Recon Updates), or pickup (wait at the hub before
    the board downloads). Values in minutes."""
    league_id: int
    measure: str
    measure_label: str
    days: int
    ceiling_minutes: float
    series: List[TurnaroundSeries] = []
