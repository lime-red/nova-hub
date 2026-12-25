"""Keep a copy of an Immortal Barons upload refused with 409 (#296).

IB names a packet once for ever, so an upload under a name the hub already has,
with different bytes, is refused. Why two packets share a name is answered by
diffing the two copies, and by the time anyone asks, the member has usually
cleared its outbound. So the refused body is kept here, beside a small record:

    <data_dir>/packets/refused/<league, e.g. 015I>/<source board>/<sha256>.brp
    <data_dir>/packets/refused/<league>/<source board>/<sha256>.json

The hub's own copy is already on disk, in packets/inbound or outbound, until
retention removes it.

- A body already kept (same sha256) is not stored again: its record counts the
  repeat and moves its last-seen time (Lime, on #296). A board in a collision
  loop re-uploads the same refused files on every sync.
- At most KEEP_PER_BOARD different bodies per league and source board; past
  that, the least recently seen goes.
- Kept copies follow `[processing] packet_retention_days`, in the retention
  pass (purge_refused). With retention off, nothing is kept: keeping for ever
  is not on offer.
- Best effort: keep() never raises. A failure is logged, and the client still
  gets its 409.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from backend.core.clock import utcnow
from backend.logging_config import get_logger

logger = get_logger(__name__)

SUBDIR = ("packets", "refused")
KEEP_PER_BOARD = 50


def board_dir(data_dir: str | Path, league: str, source: str) -> Path:
    return Path(data_dir).joinpath(*SUBDIR, league.upper(), source.upper())


def _write_atomic(path: Path, data: bytes) -> None:
    """Temp file and rename, so a reader never sees half a file."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def keep(data_dir: str | Path | None, *, league: str, filename: str, source: str,
         dest: str, content: bytes, client: str, remote: str, existing_id: int,
         existing_checksum: str | None, existing_size: int | None,
         retention_days: int, packet_days: int, now: datetime | None = None) -> dict | None:
    """Keep a refused body and its record. Returns the record, or None when
    nothing was kept (retention off, no data_dir, or a failure, which is
    logged). Never raises."""
    try:
        if not data_dir:
            return None
        if retention_days <= 0 or packet_days <= 0:
            logger.info(f"{filename}: refused copy not kept, retention is off")
            return None
        return _keep(Path(data_dir), league=league, filename=filename, source=source,
                     dest=dest, content=content, client=client, remote=remote,
                     existing_id=existing_id, existing_checksum=existing_checksum,
                     existing_size=existing_size, now=now or utcnow())
    except Exception as e:  # noqa: BLE001 - best effort, the 409 must stand
        logger.warning(f"{filename}: could not keep the refused copy: {e!r}")
        return None


def _keep(data_dir: Path, *, league, filename, source, dest, content, client, remote,
          existing_id, existing_checksum, existing_size, now) -> dict:
    sha = hashlib.sha256(content).hexdigest()
    directory = board_dir(data_dir, league, source)
    directory.mkdir(parents=True, exist_ok=True)
    record_path = directory / f"{sha}.json"
    body_path = directory / f"{sha}.brp"
    stamp = now.isoformat(timespec="seconds")

    record = None
    if record_path.exists() and body_path.exists():
        try:
            record = json.loads(record_path.read_text())
        except (OSError, ValueError):
            record = None
    if record is not None:
        record["count"] = int(record.get("count", 1)) + 1
        record["last_seen"] = stamp
        record["last_client"] = client
        record["last_remote"] = remote
        _write_atomic(record_path, json.dumps(record, indent=1).encode())
        logger.info(f"{filename} from {client} refused again, same bytes as the copy kept "
                    f"{record['first_seen']} ({record['count']} times): {body_path}")
        return record

    # The body first: a record must never point at a body that is not there.
    _write_atomic(body_path, content)
    record = {
        "filename": filename, "league": league.upper(), "source": source.upper(),
        "dest": dest.upper(), "client": client, "remote": remote,
        "first_seen": stamp, "last_seen": stamp, "count": 1,
        "size": len(content), "sha256": sha,
        "existing_packet_id": existing_id, "existing_size": existing_size,
        "existing_sha256": existing_checksum,
        "body": body_path.name,
    }
    _write_atomic(record_path, json.dumps(record, indent=1).encode())
    logger.warning(
        f"{filename} from {client} ({remote}) collides with packet {existing_id}: "
        f"kept {len(content)} bytes sha256 {sha[:12]} beside the hub's "
        f"{existing_size} bytes sha256 {(existing_checksum or '?')[:12]}, in {directory}")
    _cap(directory)
    return record


def _cap(directory: Path) -> None:
    """Keep the KEEP_PER_BOARD most recently seen bodies, by record mtime
    (written at every sighting)."""
    records = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in records[KEEP_PER_BOARD:]:
        _remove(old)


def _remove(record_path: Path) -> int:
    """Remove a record and its body. Returns the bytes freed."""
    freed = 0
    for path in (record_path.with_suffix(".brp"), record_path):
        try:
            freed += path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            pass
    return freed


def purge_refused(data_dir: str | Path | None, cutoff: datetime | None) -> tuple[int, int]:
    """Remove kept copies last seen before `cutoff`. Returns (copies, bytes).
    A cutoff of None (packet retention off) removes nothing."""
    if not data_dir or cutoff is None:
        return 0, 0
    root = Path(data_dir).joinpath(*SUBDIR)
    if not root.is_dir():
        return 0, 0
    # Rows are stamped with naive UTC (utcnow()); file times are epoch.
    cutoff_ts = (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)).timestamp()
    copies = freed = 0
    for record_path in root.glob("*/*/*.json"):
        try:
            if record_path.stat().st_mtime >= cutoff_ts:
                continue
            freed += _remove(record_path)
            copies += 1
        except OSError as e:
            logger.warning(f"retention: could not remove kept copy {record_path}: {e}")
    return copies, freed
