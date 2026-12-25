"""The rig lock stops the whole run when the run is cancelled (#310).

The live-rig workflow starts nightly.sh through sudo, so the runner may signal
sudo alone. sudo passes a TERM on to the script's shell, and sends nothing at
all when it is killed outright. Either way flock, pytest and the games used to
play on, holding the rig lock. rig_lock.sh runs on any Linux box, so its
behaviour is checked here with sleeps standing in for the run.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

RIG_LOCK_SH = Path(__file__).resolve().parent / "live" / "rig_lock.sh"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); it is dead for our purposes.
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def _wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def _lock_is_free(lock: Path) -> bool:
    return subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0


def _all_die_before_the_lock_frees(pids, lock, timeout=15.0):
    """Waits for every pid to die, checking all along that the lock is never
    free while one still lives: a waiting run must not start on a rig whose
    last run is still being stopped."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        free = _lock_is_free(lock)
        alive = [p for p in pids if _alive(p)]
        assert not (free and alive), f"lock free while {alive} still run"
        if not alive:
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def rig(tmp_path):
    """A script that takes the rig lock (in tmp_path) and runs a stand-in for
    the run: a plain child, one in a session of its own, as a subprocess
    started with start_new_session would be, and one that ignores TERM. Their
    pids land in pids."""
    lock = tmp_path / "lock"
    pids = tmp_path / "pids"
    run = tmp_path / "run.sh"
    run.write_text(
        "#!/bin/bash\n"
        f"sleep 300 & echo $! >> {pids}\n"
        f"setsid sleep 301 & echo $! >> {pids}\n"
        # One that ignores TERM, as a wedged game might: it takes the KILL.
        f"bash -c 'trap \"\" TERM; exec sleep 304' & echo $! >> {pids}\n"
        f"echo $$ >> {pids}\n"
        "wait\n")
    run.chmod(0o755)
    script = tmp_path / "locked.sh"
    script.write_text(f"source {RIG_LOCK_SH}\nrig_lock {run}\n")
    env = {k: v for k, v in os.environ.items() if k != "NOVATEST_RIG_LOCKED"}
    env.update(NOVATEST_RIG_LOCK=str(lock), NOVATEST_RIG_WATCH_SECS="0.2",
               NOVATEST_RIG_GRACE_SECS="2")
    started = []

    def start(*argv):
        proc = subprocess.Popen(list(argv) or ["bash", str(script)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(proc)
        assert _wait_until(lambda: pids.exists() and len(pids.read_text().split()) == 4)
        return proc, [int(p) for p in pids.read_text().split()]

    yield lock, script, start
    for proc in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if pids.exists():
        for pid in pids.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("sig, code", [(signal.SIGTERM, 143), (signal.SIGINT, 130),
                                        (signal.SIGHUP, 129)])
def test_a_signal_to_the_script_stops_the_whole_run_and_frees_the_lock(rig, sig, code):
    """What sudo does with the runner's TERM: it reaches the script's shell alone."""
    lock, _, start = rig
    proc, pids = start()
    assert not _lock_is_free(lock)

    proc.send_signal(sig)

    assert _all_die_before_the_lock_frees(pids, lock)
    assert proc.wait(timeout=10) == code
    assert _wait_until(lambda: _lock_is_free(lock))


def test_the_run_is_stopped_when_the_scripts_parent_is_killed_outright(rig):
    """What happens when sudo is sent KILL: nothing reaches the script, whose
    parent is simply gone."""
    lock, script, start = rig
    # The '; true' keeps bash from exec'ing the script, so it stays the parent.
    parent, pids = start("bash", "-c", f"bash {script}; true")

    parent.kill()
    parent.wait()

    assert _all_die_before_the_lock_frees(pids, lock)
    assert _wait_until(lambda: _lock_is_free(lock))


def test_the_run_is_stopped_when_the_shell_that_started_sudo_is_killed_outright(rig):
    """How the runner cancels a step: it kills the step's shell, the parent of
    sudo, which leaves sudo running and the job waiting on its output."""
    lock, script, start = rig
    step, pids = start("bash", "-c", f"bash -c 'bash {script}; true'; true")

    step.kill()
    step.wait()

    assert _all_die_before_the_lock_frees(pids, lock)
    assert _wait_until(lambda: _lock_is_free(lock))


def test_a_finished_run_passes_its_status_and_stdin_through(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "NOVATEST_RIG_LOCKED"}
    env["NOVATEST_RIG_LOCK"] = str(tmp_path / "lock")
    result = subprocess.run(
        ["bash", "-c", f"source {RIG_LOCK_SH}; rig_lock bash -c 'cat; exit 7'"],
        input="from stdin\n", capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 7, result.stderr
    assert result.stdout == "from stdin\n"
    assert _lock_is_free(tmp_path / "lock")


@pytest.mark.parametrize("release_at_once", [False, True])
def test_a_run_cancelled_while_waiting_for_the_lock_never_starts(tmp_path, release_at_once):
    """F4 on PR #316: the step shell is killed while another run holds the
    lock. When that run ends, the cancelled one must not start, even when the
    lock frees in the same moment as the cancel (during the poll's sleep)."""
    lock = tmp_path / "lock"
    started = tmp_path / "started"
    script = tmp_path / "locked.sh"
    script.write_text(f"source {RIG_LOCK_SH}\nrig_lock touch {started}\n")
    env = {k: v for k, v in os.environ.items() if k != "NOVATEST_RIG_LOCKED"}
    # A long poll, so the cancel and the release both land inside one sleep.
    env.update(NOVATEST_RIG_LOCK=str(lock), NOVATEST_RIG_WATCH_SECS="1")
    holder = subprocess.Popen(["flock", "-o", str(lock), "sleep", "300"],
                              start_new_session=True)
    try:
        assert _wait_until(lambda: not _lock_is_free(lock))
        log = tmp_path / "err"
        with log.open("w") as err:
            step = subprocess.Popen(["bash", "-c", f"bash -c 'bash {script}; true'; true"],
                                    env=env, stdout=subprocess.DEVNULL, stderr=err)
        assert _wait_until(lambda: "waiting for it" in log.read_text())
        step.kill()
        step.wait()
        if release_at_once:
            os.killpg(holder.pid, signal.SIGKILL)
        assert _wait_until(lambda: "cancelled while waiting" in log.read_text())
    finally:
        try:
            os.killpg(holder.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        holder.wait()
    time.sleep(1)
    assert not started.exists()
    assert _lock_is_free(lock)


def test_a_zombie_counts_as_gone():
    # A container whose PID 1 reaps nothing leaves a killed run's orphans as
    # zombies for good; waiting for them to exit never ended (CI on a4e1f65).
    zombie = subprocess.Popen(["true"])
    alive = subprocess.Popen(["sleep", "30"])
    try:
        deadline = time.monotonic() + 5
        while True:  # `true` has exited but is not reaped: state Z
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(zombie.pid)],
                                  capture_output=True, text=True).stdout.strip()
            if stat.startswith("Z") or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert stat.startswith("Z"), stat
        out = subprocess.run(
            ["bash", "-c", f'source "{RIG_LOCK_SH}"; _rig_alive "{zombie.pid} {alive.pid}"'],
            capture_output=True, text=True, check=True).stdout.split()
        assert out == [str(alive.pid)]
    finally:
        alive.kill()
        alive.wait()
        zombie.wait()
