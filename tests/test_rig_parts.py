"""The live rig's parts (#306): IB release, IB trunk and the games, each its own job.

The rig itself only runs on novatest-hl; what is checked here is the plumbing
that decides which part a scenario, an IB build or an argument belongs to.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LIVE = Path(__file__).resolve().parent / "live"
sys.path.insert(0, str(LIVE))

from rig import ib_builds  # noqa: E402
from rig.parts import IB_KINDS, PARTS, part_of  # noqa: E402


# -- which part a scenario is in --------------------------------------------------

@pytest.mark.parametrize("kind", ["release", "trunk"])
def test_a_scenario_played_per_build_belongs_to_its_builds_part(kind):
    assert part_of(["ib_league", "ib_build", "tmp_path"], kind) == f"ib-{kind}"


def test_the_upgrade_scenarios_belong_to_trunk():
    assert part_of(["ib_upgrade_league", "ib_upgrade", "tmp_path"]) == "ib-trunk"


def test_a_scenario_playing_the_release_alone_belongs_to_the_release():
    """The new-IB-league scenario plays the release's binary: a release that
    breaks league setup must fail the release's job, not the games'."""
    assert part_of(["hub", "fresh", "ib_release"]) == "ib-release"


def test_everything_else_belongs_to_the_games():
    assert part_of(["pristine", "hub", "fresh"]) == "games"


def test_an_ib_build_scenario_without_a_kind_is_an_error_not_a_guess():
    with pytest.raises(ValueError, match="no build kind"):
        part_of(["ib_build"], None)


def test_every_part_names_the_ib_builds_it_plays():
    assert set(IB_KINDS) == set(PARTS)
    assert IB_KINDS["ib-release"] == ("release",)
    # Trunk's upgrade scenarios start on the release, readied under trunk's own lock.
    assert IB_KINDS["ib-trunk"] == ("release", "trunk")
    assert IB_KINDS["games"] == ()


def test_run_sh_readies_the_same_builds_as_parts_py():
    """run.sh carries its own copy of the table, in a case statement."""
    text = (LIVE / "run.sh").read_text()
    for part, kinds in IB_KINDS.items():
        assert f"    {part}) ib_kinds=({' '.join(kinds)}) ;;" in text, part


# -- rig.ib_builds refreshes only the kinds it is asked for ----------------------

@pytest.fixture
def ib_root(tmp_path, monkeypatch):
    root = tmp_path / "ib"
    (root / "builds").mkdir(parents=True)
    current = root / "current.json"
    monkeypatch.setattr(ib_builds, "IB_ROOT", root)
    monkeypatch.setattr(ib_builds, "IB_CURRENT", current)
    monkeypatch.setattr(ib_builds, "BUILDS", root / "builds")
    monkeypatch.setattr(ib_builds, "_fetch_source", lambda: None)
    monkeypatch.delenv("IB_RELEASE", raising=False)
    monkeypatch.delenv("IB_TRUNK", raising=False)
    return current


def _entry(kind, version):
    return {"kind": kind, "ref": kind, "commit": "0" * 40, "version": version,
            "binary": f"/nowhere/{kind}/immortal-barons", "checked_at": "2026-12-22T03:00:00+00:00"}


def test_naming_a_kind_refreshes_it_and_keeps_the_others_entry(ib_root, monkeypatch, capsys):
    old_trunk = _entry("trunk", "immortal-barons 0.3.2-dev (2ca237b)")
    ib_root.write_text(json.dumps({"release": _entry("release", "immortal-barons 0.3.0 (aaaaaaa)"),
                                   "trunk": old_trunk}))
    monkeypatch.setattr(ib_builds, "release", lambda pin: _entry("release", "immortal-barons 0.3.1 (e5abb98)"))
    monkeypatch.setattr(ib_builds, "trunk", lambda pin: pytest.fail("trunk was not asked for"))

    assert ib_builds.main(["release"]) == 0

    chosen = json.loads(ib_root.read_text())
    assert chosen["release"]["version"] == "immortal-barons 0.3.1 (e5abb98)"
    assert chosen["release"]["checked_at"] > "2026-12-22T03:00:00+00:00"
    assert chosen["trunk"] == old_trunk
    assert capsys.readouterr().out == "IB release immortal-barons 0.3.1 (e5abb98)\n"
    assert not ib_root.with_name("current.json.part").exists()


def test_no_kind_named_refreshes_both(ib_root, monkeypatch):
    monkeypatch.setattr(ib_builds, "release", lambda pin: _entry("release", "r"))
    monkeypatch.setattr(ib_builds, "trunk", lambda pin: _entry("trunk", "t"))
    assert ib_builds.main([]) == 0
    assert {k: v["version"] for k, v in json.loads(ib_root.read_text()).items()} == \
        {"release": "r", "trunk": "t"}


def test_a_trunk_that_does_not_build_is_recorded_for_trunk_alone(ib_root, monkeypatch):
    def broken(pin):
        raise RuntimeError("trunk 2ca237b does not build")

    ib_root.write_text(json.dumps({"release": _entry("release", "r")}))
    monkeypatch.setattr(ib_builds, "trunk", broken)
    assert ib_builds.main(["trunk"]) == 0
    chosen = json.loads(ib_root.read_text())
    assert chosen["trunk"]["error"] == "trunk 2ca237b does not build"
    assert chosen["release"]["version"] == "r"


def test_an_unknown_kind_is_refused_before_anything_is_touched(ib_root, capsys):
    assert ib_builds.main(["nightly"]) == 2
    assert "not an IB build kind: nightly" in capsys.readouterr().err
    assert not ib_root.exists()


# -- the scripts refuse a part they do not know -----------------------------------

def _script(name, *args, **env):
    # NOVATEST_RIG_LOCKED: past rig_lock, which would flock /run/lock.
    return subprocess.run(["bash", str(LIVE / name), *args], capture_output=True, text=True,
                          env={**os.environ, "NOVATEST_RIG_LOCKED": "1", **env}, timeout=30)


@pytest.mark.parametrize("args", [
    ("main", "abc1234", "everything"),
    ("main", "abc1234", "--part"),
    ("main", "abc1234", "ib-release; id"),
    ("main", "abc1234", "ib-release", "-k", "ib"),
])
def test_nightly_sh_refuses_anything_but_a_known_part(args):
    """It is the one command the runner may sudo, so its arguments are checked
    there, before it fetches or moves the checkout."""
    result = _script("nightly.sh", *args)
    assert result.returncode == 2, result.stderr
    assert "not a part" in result.stderr or "usage" in result.stderr


def test_run_sh_refuses_an_unknown_part():
    result = _script("run.sh", "--part", "trunk", NOVATEST_PYTHON=sys.executable)
    assert result.returncode == 2
    assert "--part trunk: not one of ib-release, ib-trunk, games" in result.stderr
