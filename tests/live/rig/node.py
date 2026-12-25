"""Run a game command on one node's install, as that node's unix user.

Nodes are separate users, so the test process (running as the rig owner) reaches
them through sudo. Everything a scenario needs from a node is here: make it
produce a packet, hand it one, see what it emitted.
"""
import getpass
import re
import subprocess
import time
from pathlib import Path

from rig.layout import (
    DOSEMU_CONF, LEAGUES, LOGS, NODES, REDATE, VENV_PYTHON, League, Node,
)

# Only INBOUND/OUTBOUND/PLANETARY accept /DETAILED, and it is what puts the
# per-item "Type: <x> <src>-> <dst>" lines in the transcript. Without it the run
# is identical but what moved between nodes is invisible.
DETAILED = {"INBOUND", "OUTBOUND", "PLANETARY"}


def _sudo(node: Node, *args) -> list:
    """Run as the node's own user -- unless we already are it.

    The rig runs as the hub user, which owns the hub's own installs and so needs
    no sudo for them (and is not permitted to sudo to itself).
    """
    if node.user == getpass.getuser():
        return list(args)
    return ["sudo", "-u", node.user, "--", *args]


# BRE refuses a game run whose clock reads earlier than the time it stored on
# the last one -- "Computer Clock has been tampered with", or just an exit, if
# the screen capture misses the line -- and it compares to a fraction of a
# second. A fresh dosemu's clock starts from the host's truncated to the whole
# second, so up to a second behind. A run started within a second of the last
# one ending can read an earlier time than the last one stored, and does nothing
# (#201). Measured on the rig on 2026-12-07: DOS clock set to the start of the
# second the PLANETARY ended in, 1 refusal in 8 (it had ended at .83); set to
# the next second, 0 in 8. SCORES, ROUTEINFO and BBSINFO don't check.
#
# The hub's own runs are minutes apart. Only the rig fires turns back to back.
CLOCK_STEP = 1.1
_last_run: dict = {}


def clock_step(install: Path):
    """Wait until the last game run on this install is a clock step behind."""
    wait = _last_run.get(install, 0.0) + CLOCK_STEP - time.monotonic()
    if wait > 0:
        time.sleep(wait)


def ran(install: Path):
    """Note that a game run on this install has just ended."""
    _last_run[install] = time.monotonic()


def run(league: League, node: Node, command: str = "PLANETARY",
        tag: str = "run", timeout: int = 240, date: str = None) -> Path:
    """Run `<GAME>.EXE <command>` on this node's install. Returns the transcript path.

    `FULL` is deliberately not supported: it is the *player* path, not a
    maintenance command, and headless it blocks forever on "Do you want ANSI
    Graphics? (Y/n)".
    """
    assert command.upper() != "FULL", (
        "FULL is the interactive player path and will hang headless; "
        "use PLANETARY for maintenance"
    )
    install = league.install_path(node)
    flag = " /DETAILED" if command.upper() in DETAILED else ""
    log = LOGS / f"{tag}_{league.dirname(node.index)}_{command.lower()}.log"

    # `date` is "YYYYMMDD", and makes the game believe that is today. The TSR is
    # installed and removed around the command so it cannot leak into the next
    # run. Nothing outside the game sees the faked date.
    redate_in = f"REDATE /i{date}\\r\\n" if date else ""
    redate_out = "REDATE /r\\r\\n" if date else ""

    script = (
        "import sys; sys.path.insert(0, '.');"
        "from pathlib import Path;"
        "from sr_harness.run import run as dosrun;"
        "from rig.layout import DOSEMU_CONF;"
        f"t = Path({str(install)!r});"
        # REDATE.COM lives in the shared media dir, not in the fixture, so it is
        # copied in on demand rather than baked into every install.
        f"import shutil;"
        f"({'shutil.copy(' + repr(str(REDATE)) + ', t / \'REDATE.COM\')' if date else 'None'});"
        f"(t / 'RUN.BAT').write_bytes("
        f"  '@ECHO OFF\\r\\nC:\\r\\nCD {league.dos_path(node)}\\r\\n"
        f"{redate_in}"
        f"{league.g.exe} {command.upper()}{flag}\\r\\n"
        f"{redate_out}EXIT\\r\\n'.encode());"
        # inuse.flg is the game's mutex. An uncleanly killed run leaves one behind
        # and every later run then exits 1 having printed nothing about why.
        "(t / 'inuse.flg').unlink(missing_ok=True);"
        f"rc = dosrun(['/usr/bin/dosemu', '-f', str(DOSEMU_CONF), '-K', str(t),"
        f" '-E', 'RUN.BAT'], {str(log)!r}, timeout={timeout});"
        "(t / 'inuse.flg').unlink(missing_ok=True);"
        "print(rc)"
    )
    clock_step(install)
    try:
        result = subprocess.run(
            _sudo(node, str(VENV_PYTHON), "-c", script),
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True,
        )
    finally:
        ran(install)
    if result.returncode != 0:
        raise RuntimeError(
            f"could not run {command} on {league.league_id} node {node.index}: "
            f"{result.stderr.strip()}"
        )
    return log


def outbound(league: League, node: Node) -> list:
    return _ls(league, node, "OUTBOUND")


def inbound(league: League, node: Node) -> list:
    return _ls(league, node, "INBOUND")


def _ls(league: League, node: Node, sub: str) -> list:
    install = league.install_path(node)
    result = subprocess.run(
        _sudo(node, "sh", "-c", f"ls -1 {install / sub} 2>/dev/null || true"),
        capture_output=True, text=True, check=True,
    )
    return sorted(n for n in result.stdout.split() if n)


def read(league: League, node: Node, sub: str, filename: str) -> bytes:
    install = league.install_path(node)
    result = subprocess.run(
        _sudo(node, "cat", str(install / sub / filename)),
        capture_output=True, check=True,
    )
    return result.stdout


def force_packet(league: League, node: Node, kind: str = "REQUEST",
                 tag: str = "force", date: str = None) -> Path:
    """Make this node emit another packet today, without waiting for tomorrow.

    A second PLANETARY on the same game day emits nothing -- daily maintenance
    has already run. But the games will happily produce more traffic when there
    is something to say, and that can be asked for directly:

        REQUEST   create a recon request to every other board (and a recon back)
        RECON     create a recon for every other board, requesting nothing back

    Neither writes a packet by itself; both queue traffic that the next OUTBOUND
    packages. So this is REQUEST/RECON followed by OUTBOUND, and the result is a
    real packet with the next sequence number.

    Clear the outbound folder first if you want the new packet on its own: a
    pending packet for the same destination is added to rather than replaced.

    PASS `date` WHENEVER THE INSTALL HAS BEEN ADVANCED BY A DATED RUN -- it must
    be the same game day. Going back in time is not a soft failure: the game
    prints nothing at all and exits, leaving a transcript that is pure dosemu
    banner and no packet. This now raises when either step prints nothing of
    its own (#201), but the error can't tell a missing date from a dud run.
    Measured on 900B node 02 on 2026-10-26, after a PLANETARY dated 20261027:

        undated REQUEST+OUTBOUND  ->  no packet, 2127-byte transcript
        dated   REQUEST+OUTBOUND  ->  900b0201.003, 5678-byte transcript

    A scenario that plays several game days and also wants same-day traffic is
    the only shape that hits this, which is why it went unnoticed: no test mixed
    the two until the sequence-number law needed measuring under load.
    """
    kind = kind.upper()
    assert kind in ("REQUEST", "RECON"), f"unknown traffic generator {kind!r}"
    _run_until(league, node, kind, f"{tag}_{kind.lower()}", date, QUEUED[kind])
    return _run_until(league, node, "OUTBOUND", f"{tag}_outbound", date, PACKED)


def pack_outbound(league: League, node: Node, tag: str = "pack", date: str = None) -> Path:
    """Run OUTBOUND alone: pack whatever traffic the game still holds into a
    packet. Raises if the game printed no "Outbound mail for" in two tries,
    which is also what it does when it holds nothing."""
    return _run_until(league, node, "OUTBOUND", tag, date, PACKED)


# What each step prints when it has done its job, the same in BRE and FE. A run
# that never got going prints the dosemu banner and nothing of the game's (#201).
QUEUED = {"REQUEST": b"recon requests created", "RECON": b"Global recons created"}
PACKED = b"Outbound mail for"
# What a PLANETARY prints when the game day's maintenance runs. Any one will
# do: the 4 Hz screen repaint can miss a line that scrolls past.
MAINTAINED = (b"Running Daily Maintenance", b"Daily Maintainence Complete",
              b"Checking for Dead Empires", b"Updating Daily News Bulletin")
TRIES = 2


def maintain(league: League, node: Node, tag: str, date: str = None) -> Path:
    """Run PLANETARY for a game day, and again if maintenance did not run.

    Now and then a dated PLANETARY prints the dosemu banner and the game's
    start-up, then nothing: no maintenance (#281, on 900B node 02 in
    test_sequence_numbers_are_not_dense_across_days). It is the dud run of
    #201, which CLOCK_STEP made rarer. A retry is safe: PLANETARY reads no keys,
    and a run that has done the day's maintenance does nothing more on a second
    try. Raises, with both transcripts' tails, if neither ran it.
    """
    return _run_until(league, node, "PLANETARY", tag, date, MAINTAINED)


def _run_until(league: League, node: Node, command: str, tag: str, date: str,
               marker) -> Path:
    """Run a batch command, and again if its transcript lacks `marker` (bytes,
    or a tuple of which any one will do).

    Now and then a run under dosemu does nothing: on 2026-12-07 a forced REQUEST
    on 900B node 02 wrote no packet and the next one wrote the packet this one
    should have (#201). CLOCK_STEP removes the cause found so far; this is the
    backstop, and it names the transcript if something else turns up. A second
    try is safe because these commands read no keys, so nothing queued by an
    extra run can be taken by a later prompt, and a duplicate REQUEST or RECON
    only queues traffic the same OUTBOUND packs.

    Each try gets its own transcript, so the failed one is still there to read.
    """
    seen = []
    for attempt in range(1, TRIES + 1):
        log = run(league, node, command,
                  tag=tag if attempt == 1 else f"{tag}_try{attempt}", date=date)
        text = _read_log(node, log)
        markers = marker if isinstance(marker, tuple) else (marker,)
        if any(m in text for m in markers):
            return log
        seen.append((log, text))
    tails = "\n".join(
        f"--- {log} ({len(text)} bytes) ends:\n{_tail(text)}" for log, text in seen)
    wanted = " or ".join(repr(m.decode()) for m in markers)
    raise RuntimeError(
        f"{command} on {league.league_id} node {node.index} printed no "
        f"{wanted} in {TRIES} tries"
        + ("" if date else "; if the install was advanced by a dated run, pass "
           "that date") + f"\n{tails}")


def _read_log(node: Node, log: Path) -> bytes:
    result = subprocess.run(_sudo(node, "cat", str(log)), capture_output=True)
    return result.stdout


def _tail(text: bytes, lines: int = 6) -> str:
    plain = re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", text).replace(b"\r", b"\n")
    kept = [line for line in plain.decode("cp437", "replace").split("\n") if line.strip()]
    return "\n".join(kept[-lines:])


def take_outbound(league: League, node: Node):
    """Collect and remove everything the node has queued for sending.

    Returns [(filename, payload)] -- the same thing nova-client would upload.
    """
    collected = []
    for name in outbound(league, node):
        collected.append((name, read(league, node, "OUTBOUND", name)))
    install = league.install_path(node)
    subprocess.run(
        _sudo(node, "sh", "-c", f"rm -f {install / 'OUTBOUND'}/*"), check=True
    )
    return collected


def give_inbound(league: League, node: Node, filename: str, payload: bytes):
    """Deliver a packet into a node's inbound, the way a real download would."""
    install = league.install_path(node)
    subprocess.run(
        _sudo(node, "tee", str(install / "INBOUND" / filename)),
        input=payload, capture_output=True, check=True,
    )


def set_route(league: League, node: Node, *lines: str):
    """Write ROUTE.CFG, the game's own routing override.

    With HOST routing in the nodes file every node sends everything to node 1, so a
    direct node-to-node packet never appears. `ROUTE 3 3` restores node 3 to
    direct (per DOCS/ROUTE.SAM), which is how a scenario gets a genuine
    `900b0203.nnn` rather than a synthesised one.

    A fixture restore removes it, so this only lasts for the current test.
    """
    install = league.install_path(node)
    body = "".join(f"{line}\r\n" for line in lines)
    subprocess.run(
        _sudo(node, "tee", str(install / "ROUTE.CFG")),
        input=body.encode(), capture_output=True, check=True,
    )


def set_inbound_path(league: League, node: Node, dos_path: str):
    """Rewrite line 4 of bbs.cfg -- the DOS path the game reads packets from.

    This is the R-3 lever. Production league fe_015 has a line 4 the game cannot
    traverse, and nothing anywhere reports it: the run completes, every phase
    marker prints, and not one packet is ingested.

    A fixture restore puts the original back.
    """
    install = league.install_path(node)
    result = subprocess.run(
        _sudo(node, "cat", str(install / "bbs.cfg")), capture_output=True, check=True
    )
    lines = result.stdout.decode("latin-1").split("\r\n")
    assert len(lines) > 3, "bbs.cfg is too short to have an inbound line"
    lines[3] = dos_path
    subprocess.run(
        _sudo(node, "tee", str(install / "bbs.cfg")),
        input="\r\n".join(lines).encode("latin-1"),
        capture_output=True, check=True,
    )
