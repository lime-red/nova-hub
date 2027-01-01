"""Which packets the hub's own Immortal Barons refused, and why (#407).

IB says so itself, one sentence per refusal, on its output and in
planetary.log:

    A packet from node 2 named its board "SJ eqx-hl #1", but the roster calls
      node 2 "eqx-hl", so it was refused. The two must match exactly.

It exits 1 for a fault it hasn't reported before, and the run is marked failed,
but the sentence names a node, not a file. The packets handed to the game name
their sender (FromNode) and its board (FromBoard), so the refused ones can be
told from the rest:

- A name mismatch marks the packets from that node whose FromBoard is the name
  IB quotes.
- Any other refusal marks a packet only if it was the one packet from that node
  in the run: the sentence can't say which of several it meant.
- With no sentence, a packet whose FromBoard isn't the name the roster the game
  was given calls its node is marked too. IB refuses it by its own rule, and
  may not say so again on a later run. Whitespace is evened out on both sides,
  so a difference IB might not count never marks a packet.

The result is stored as the BRE/FE duplicates are (Packet.game_ignored_*,
#402), with the reason in Packet.game_ignored_reason, so Member Status,
Traffic and Attacks show both the same way.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from backend.services import ib_packet

REFUSAL = re.compile(r"A packet from node (\d+) (.+?), so it was refused\.")
NAMED = re.compile(r'named its board "(.*)", but the roster calls node \d+ "(.*)"$')


@dataclass
class Refused:
    packet: object          # the Packet row the game was given
    reason: str             # IB's sentence, or one in its words
    records: List[dict] = field(default_factory=list)


def _even(text) -> str:
    return " ".join(str(text).split())


def _storable(text: str) -> str:
    """Text SQLite can store: JSON lets a packet carry an unpaired surrogate,
    which would fail the provider's later commit, not this (F5)."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def refusals(output: Optional[str]) -> Dict[int, List[str]]:
    """node -> what IB said of each packet from it that it refused: the part
    of the sentence between the node and "so it was refused". IB wraps its
    lines, so each line break and the indent around it become one space; the
    spaces inside a quoted name are kept as they are (#408 F7). Each sentence
    appears on the console and again on the closing error line, so each is
    kept once."""
    out: Dict[int, List[str]] = {}
    flat = re.sub(r"[ \t]*\r?\n[ \t]*", " ", output or "")
    for node, said in REFUSAL.findall(flat):
        reasons = out.setdefault(int(node), [])
        if said not in reasons:
            reasons.append(said)
    return out


def roster_names(content: Optional[str]) -> Dict[int, str]:
    """node -> its board's name, from an ibnodes.dat: entries end at a blank
    line, and each begins with the node number (the hub's may say RELAY) and
    the name."""
    out: Dict[int, str] = {}
    for entry in re.split(r"\r?\n\s*\r?\n", content or ""):
        lines = [line.strip() for line in entry.strip().splitlines()]
        if len(lines) < 2:
            continue
        head = lines[0].split()
        if head and head[0].isdigit():
            out[int(head[0])] = lines[1]
    return out


def summary(p: dict) -> List[dict]:
    """What a packet held: each section that has anything in it, and how many
    entries. Never what they say: a message's text stays in the packet."""
    out = []
    for key, value in p.items():
        if isinstance(value, list) and value:
            out.append({"type": _storable(key), "count": len(value)})
        elif isinstance(value, dict) and value:
            out.append({"type": _storable(key), "count": 1})
    return out


def _node(index) -> Optional[int]:
    try:
        return int(index, 16)
    except (TypeError, ValueError):
        return None


def find(output: Optional[str], handed: Sequence[Tuple[object, bytes]],
         roster: Optional[str], complete: bool = False) -> List[Refused]:
    """The packets of `handed` (the row, and the bytes the game was given,
    each one it consumed) that the game refused. `roster` is the ibnodes.dat
    the game ran with, or None. `complete`: `handed` is every packet the game
    found in its inbound. Only then can a refusal that names no board be laid
    on a node's one packet: a file left from an earlier run may be the one."""
    said = refusals(output)
    names = roster_names(roster)
    parsed = []
    for packet, data in handed:
        try:
            p = ib_packet.parse(data)
        except ib_packet.PacketFormatError:
            complete = False    # it may be the one IB meant
            continue            # not a packet this can read; never marked
        node = ib_packet._int(p.get("FromNode"))
        if node is None:
            node = _node(getattr(packet, "source_bbs_index", None))
        parsed.append((packet, p, node))
    per_node: Dict[Optional[int], int] = {}
    for _, _, node in parsed:
        per_node[node] = per_node.get(node, 0) + 1

    out = []
    for packet, p, node in parsed:
        # The whole name: the display helper cuts it at 64 characters (F4).
        raw = p.get("FromBoard")
        board = (raw.strip() or None) if isinstance(raw, str) else None
        reason = None
        for text in said.get(node, []):
            m = NAMED.search(text)
            if m is not None:
                if board is not None and m.group(1) == board and m.group(1) != m.group(2):
                    reason = text
                    break
            elif complete and per_node[node] == 1:
                reason = text
                break
        if reason is None and node in names and board is not None \
                and _even(board) != _even(names[node]):
            reason = (f'named its board "{board}", but the roster calls node {node} '
                      f'"{names[node]}"')
        if reason is not None:
            out.append(Refused(packet, _storable(
                f"A packet from node {node} {reason}, so it was refused."), summary(p)))
    return out


def mark(refused: Sequence[Refused], run_id: int) -> None:
    """Record each on its packet row, as game_ignored.mark does, with why."""
    import json
    for r in refused:
        r.packet.game_ignored_run_id = run_id
        r.packet.game_duplicate_of = None
        r.packet.game_ignored_reason = r.reason
        r.packet.game_ignored_records = json.dumps(r.records)
