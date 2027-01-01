"""Packets the hub's own BRE or FE read and threw away as duplicates (#402).

Both games keep the 12-byte header of each file they read and skip a file whose
header they have seen. The transcript says only that:

    Processing Incoming Data from Node 2
    Duplicate File - Ignoring

The header is a time and eight bytes derived from it, and nothing in it is the
board's own. So two boards whose maintenance writes a packet in the same second
write the same header, and the hub's game keeps only the first it reads. On dev
on 31 Dec 2026, sj1 and sj2 (one nova-client daemon on eqx-hl) did that after a
reset. sj1's only Routing List went with the dropped file, and the league page
said "routing information missing" with no hint why.

Which file was dropped isn't in the transcript, and the order the game reads
its inbound folder in is the filesystem's. But each file the game does read is
listed record by record, as `DeCompress: Old: <packed> New: <unpacked> ...
<src>-> <dst>`. A file handed to the game, and consumed, that has a record the
transcript never lists was not read. Among a node that the transcript says had a
file ignored, that file is the ignored one. Its "duplicate of" is the file from
the same run that the game did read with the same header, if there is one;
otherwise it repeated a file from an earlier run.

Nothing here guesses: for a node the transcript says had a file ignored,
unless exactly one file is left over, nothing is marked and it is logged.
"""
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from backend.services import bre_packet, fe_packet
from backend.services.transcript_service import clean, parse

DUPLICATE = "Duplicate File"
_FROM_NODE = re.compile(r"Processing Incoming Data from Node\s*(\d+)")


@dataclass
class Ignored:
    packet: object                        # the Packet row
    duplicate_of: Optional[str]           # the file read in its place, this run
    records: List[dict] = field(default_factory=list)


def ignoring_nodes(transcript: str) -> Set[int]:
    """The nodes the game says it ignored a file from: each "Duplicate File"
    belongs to the "from Node" line before it. A repainted screen repeats both,
    so this is a set."""
    text = clean((transcript or "").encode("utf-8", errors="replace"))
    nodes, node = set(), None
    marks = sorted([(m.start(), int(m.group(1))) for m in _FROM_NODE.finditer(text)]
                   + [(m.start(), None) for m in re.finditer(re.escape(DUPLICATE), text)],
                   key=lambda m: m[0])
    for _, n in marks:
        if n is not None:
            node = n
        elif node is not None:
            nodes.add(node)
    return nodes


def _records(data: bytes, game_letter: str) -> List[bre_packet.Record]:
    return fe_packet.parse(data) if game_letter == "F" else bre_packet.parse(data)


def summary(records: Sequence[bre_packet.Record]) -> List[dict]:
    """What a file held, as a transcript would list it: types and nodes only.
    The contents are game state and stay in the packet."""
    return [{"type": r.name, "src": r.src, "dst": r.dst, "size": len(r.data)} for r in records]


def find(transcript: str, handed: Sequence[Tuple[object, bytes]], game_letter: str
         ) -> Tuple[List[Ignored], Set[int]]:
    """The files of `handed` (packet row, bytes as given to the game, all of
    them consumed) that the game ignored, and the nodes it says it ignored a
    file from that none of them accounts for."""
    nodes = ignoring_nodes(transcript)
    if not nodes:
        return [], set()
    # Type too: Dummy Data and Recon Request are both 2 bytes on the same
    # route, and only the name tells them apart.
    read = {(_name(r["type"]), r["src"], r["dst"], r["size_before"], r["size_after"])
            for r in parse((transcript or "").encode("utf-8", errors="replace"))[0]
            if r.get("kind") == "item" and r.get("direction") == "in"}
    parsed: Dict[int, List[bre_packet.Record]] = {}
    for i, (_, data) in enumerate(handed):
        try:
            parsed[i] = _records(data, game_letter)
        except bre_packet.PacketFormatError:
            continue          # not a file this can read; never marked
    keys = {i: {(_name(r.name), r.src, r.dst, r.packed, len(r.data)) for r in recs}
            for i, recs in parsed.items()}
    was_read = {i: k <= read for i, k in keys.items()}
    out, unaccounted = [], set()
    for node in sorted(nodes):
        mine = [i for i, (p, _) in enumerate(handed)
                if i in parsed and _node(p.source_bbs_index) == node]
        left = [i for i in mine if not was_read[i]]
        # Exactly one, or nothing is marked: a repaint can cut a record line
        # from a file the game did read, and the transcript doesn't say how
        # many files it skipped.
        if len(left) != 1:
            unaccounted.add(node)
            continue
        # And the transcript must not hold a record only that file could have
        # given: then the game read it, and a cut line hides the one it didn't.
        others = set().union(*(k for j, k in keys.items() if j != left[0]))
        if (keys[left[0]] & read) - others:
            unaccounted.add(node)
            continue
        for i in left:
            packet, data = handed[i]
            twins = [j for j, matched in was_read.items()
                     if matched and j != i
                     and handed[j][1][:bre_packet.HEADER_SIZE] == data[:bre_packet.HEADER_SIZE]]
            # Several read files share its header: any of them may itself
            # have been skipped, so name none. That it was a duplicate stands:
            # the game said so, and only for a header it had already seen.
            twin = handed[twins[0]][0].filename if len(twins) == 1 else None
            out.append(Ignored(packet, twin, summary(parsed[i])))
    return out, unaccounted


def _name(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _node(index: str) -> Optional[int]:
    try:
        return int(index, 16)
    except (TypeError, ValueError):
        return None


def mark(ignored: Sequence[Ignored], run_id: int) -> None:
    """Record each on its packet row (Packet.game_ignored_*)."""
    for i in ignored:
        i.packet.game_ignored_run_id = run_id
        i.packet.game_duplicate_of = i.duplicate_of
        i.packet.game_ignored_records = json.dumps(i.records)


def records_of(packet) -> List[dict]:
    """The stored summary, or none if it can't be read."""
    try:
        value = json.loads(packet.game_ignored_records or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []
