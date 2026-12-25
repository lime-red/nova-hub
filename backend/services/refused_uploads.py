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
- One board's folder is changed under its own lock (`.lock`, flock), by keep()
  and by the retention pass alike, so retention can't delete a copy that is
  being seen again. Under that lock, a body left without its record (a record
  write that failed) and temp files of an interrupted write are swept away.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from backend.core.clock import utcnow
from backend.logging_config import get_logger

logger = get_logger(__name__)

SUBDIR = ("packets", "refused")
KEEP_PER_BOARD = 50
# How long keep() waits for a board's lock (held by retention, or by another
# keep) before giving up on the copy. The 409 never waits for longer.
KEEP_LOCK_WAIT = 10.0


class _LockBusy(Exception):
    pass


def board_dir(data_dir: str | Path, league: str, source: str) -> Path:
    return Path(data_dir).joinpath(*SUBDIR, league.upper(), source.upper())


@contextmanager
def _board_lock(directory: Path, wait: float | None = None):
    """Exclusive, across processes, for one league and source board. With
    `wait`, gives up after that many seconds by raising _LockBusy."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        if wait is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise _LockBusy(directory) from None
                    time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _sweep_incomplete(directory: Path) -> tuple[int, int]:
    """Under the board lock: remove temp files and bodies with no record.
    Returns (bodies, bytes) removed."""
    bodies = freed = 0
    for tmp in directory.glob(".*.part"):
        tmp.unlink(missing_ok=True)
    for body in directory.glob("*.brp"):
        if not body.with_suffix(".json").exists():
            try:
                size = body.stat().st_size
                body.unlink()
            except FileNotFoundError:
                continue
            bodies += 1
            freed += size
    return bodies, freed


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
        with _board_lock(board_dir(data_dir, league, source), wait=KEEP_LOCK_WAIT):
            return _keep(Path(data_dir), league=league, filename=filename, source=source,
                         dest=dest, content=content, client=client, remote=remote,
                         existing_id=existing_id, existing_checksum=existing_checksum,
                         existing_size=existing_size, now=now or utcnow())
    except _LockBusy:
        logger.warning(f"{filename}: refused copy not kept, its board's folder stayed locked "
                       f"for {KEEP_LOCK_WAIT:g}s (retention running?)")
        return None
    except Exception as e:  # noqa: BLE001 - best effort, the 409 must stand
        logger.warning(f"{filename}: could not keep the refused copy: {e!r}")
        return None


def _keep(data_dir: Path, *, league, filename, source, dest, content, client, remote,
          existing_id, existing_checksum, existing_size, now) -> dict:
    sha = hashlib.sha256(content).hexdigest()
    directory = board_dir(data_dir, league, source)
    directory.mkdir(parents=True, exist_ok=True)
    _sweep_incomplete(directory)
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
    try:
        _write_atomic(record_path, json.dumps(record, indent=1).encode())
    except Exception:
        # No record, no body: neither the cap nor retention would ever see it.
        body_path.unlink(missing_ok=True)
        raise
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


def _cutoff_ts(cutoff: datetime) -> float:
    # Rows are stamped with naive UTC (utcnow()); file times are epoch.
    return (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)).timestamp()


def purge_refused(data_dir: str | Path | None, cutoff: datetime | None) -> tuple[int, int]:
    """Remove kept copies last seen before `cutoff`, and any body left without
    its record. Returns (files, bytes): a copy counts once. A cutoff of None
    (packet retention off) removes nothing."""
    if not data_dir or cutoff is None:
        return 0, 0
    root = Path(data_dir).joinpath(*SUBDIR)
    if not root.is_dir():
        return 0, 0
    cutoff_ts = _cutoff_ts(cutoff)
    copies = freed = 0
    for directory in sorted(p for p in root.glob("*/*") if p.is_dir()):
        try:
            with _board_lock(directory):
                swept, swept_bytes = _sweep_incomplete(directory)
                copies += swept
                freed += swept_bytes
                for record_path in directory.glob("*.json"):
                    try:
                        if record_path.stat().st_mtime >= cutoff_ts:
                            continue
                    except FileNotFoundError:
                        continue
                    freed += _remove(record_path)
                    copies += 1
        except OSError as e:
            logger.warning(f"retention: could not clear kept copies in {directory}: {e}")
    return copies, freed


def preview_refused(data_dir: str | Path | None, cutoff: datetime | None) -> tuple[int, int]:
    """What purge_refused would remove, without removing it: (files, bytes)."""
    if not data_dir or cutoff is None:
        return 0, 0
    root = Path(data_dir).joinpath(*SUBDIR)
    if not root.is_dir():
        return 0, 0
    cutoff_ts = _cutoff_ts(cutoff)
    count = total = 0
    for body in root.glob("*/*/*.brp"):  # a body without a record would go too
        record = body.with_suffix(".json")
        try:
            if record.exists() and record.stat().st_mtime >= cutoff_ts:
                continue
            total += body.stat().st_size
            if record.exists():
                total += record.stat().st_size
            count += 1
        except OSError:
            continue
    return count, total
