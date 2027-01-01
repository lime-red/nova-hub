"""Packets an admin cleared out of the way (#417).

Two kinds, both from the console's admin views:

- **A refusal or duplicate, dismissed.** The hub's game threw a packet away
  (game_ignored, #402; game_refused, #407) and Member Status says so until the
  window passes. Dismissing it stamps the packet row (game_ignore_dismissed_*)
  and Member Status stops showing it. Nothing is deleted: the row keeps its
  record and the copy in packets/processed stays for retention to remove.
- **A held Immortal Barons packet, discarded.** The hub's game keeps packets it
  can't use yet in its `held/` folder for HeldPacketDays. One that never will be
  usable (caught up in a protocol bump, say) is moved out to
  `packets/discarded/<league>/`: early, what the game's expiry does anyway.
  Kept there for `[processing] packet_retention_days`, counted from the discard.
"""
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from backend.logging_config import get_logger

logger = get_logger(context="discarded_packets")

SUBDIR = ("packets", "discarded")
# IB packet files as the game names them: no folders, no hidden files.
_HELD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.brp$", re.IGNORECASE)


class NotDiscarded(Exception):
    """Why a held packet can't be discarded; status is the HTTP answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def valid_held_name(name: str) -> bool:
    return bool(_HELD_NAME.match(name or "")) and ".." not in name


def discard_held(held_dir: Path, data_dir: Path, full_id: str, name: str) -> Path:
    """Move `name` out of the hub game's held folder into
    packets/discarded/<full_id>/, and return where it went. The caller holds
    the processing lock, so the game isn't running. A name already there gets
    a numbered twin rather than replacing it."""
    if not valid_held_name(name):
        raise NotDiscarded(400, "That is not the name of a held packet")
    src = held_dir / name
    if not src.is_file():
        raise NotDiscarded(404, f"The hub's game is not holding {name}")
    dest_dir = Path(data_dir).joinpath(*SUBDIR, full_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{name}.{n}"
        n += 1
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(str(src), str(dest))   # another filesystem
    now = time.time()
    os.utime(dest, (now, now))             # retention counts from the discard
    return dest


def _files(data_dir) -> list:
    if not data_dir:
        return []
    root = Path(data_dir).joinpath(*SUBDIR)
    if not root.is_dir():
        return []
    return [p for p in root.glob("*/*") if p.is_file()]


def _aged(data_dir, cutoff: Optional[datetime]) -> list:
    if cutoff is None:
        return []
    from backend.services.retention_service import RetentionService
    cutoff_ts = RetentionService._cutoff_ts(cutoff)
    out = []
    for p in _files(data_dir):
        try:
            if p.stat().st_mtime < cutoff_ts:
                out.append(p)
        except OSError:
            continue
    return out


def preview_discarded(data_dir, cutoff: Optional[datetime]) -> tuple:
    """(files, bytes) a purge would remove. A cutoff of None removes nothing."""
    total = 0
    aged = _aged(data_dir, cutoff)
    for p in aged:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return len(aged), total


def purge_discarded(data_dir, cutoff: Optional[datetime]) -> tuple:
    """Remove discarded packets discarded before `cutoff`: (files, bytes)."""
    files = freed = 0
    for p in _aged(data_dir, cutoff):
        try:
            size = p.stat().st_size
            p.unlink()
        except OSError as e:
            logger.warning(f"retention: could not remove discarded packet {p}: {e}")
            continue
        files += 1
        freed += size
    return files, freed
