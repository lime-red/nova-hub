"""The parts of a rig run, so the nightly can report each one on its own (#306).

    run.sh --part ib-release     # the IB release's scenarios
    run.sh --part ib-trunk       # IB trunk's, and the release -> trunk upgrade
    run.sh --part games          # everything else: BRE, Falcon's Eye, the hub

A run without --part plays all three, as before. The live-rig workflow runs
them as three jobs, so IB trunk failing leaves the IB release's job green: the
release job's result is what says a release is safe to roll out.

This module imports nothing from the rig, so the unit suite can check it off
the rig (tests/test_rig_parts.py).
"""

PARTS = ("ib-release", "ib-trunk", "games")

# The IB builds each part plays, and so the ones rig.ib_builds readies for it,
# under that run's own rig lock. Trunk's upgrade scenarios start on the release,
# so the trunk part readies it too rather than trust what another run left.
IB_KINDS = {"ib-release": ("release",), "ib-trunk": ("release", "trunk"), "games": ()}


def part_of(fixturenames, ib_kind=None) -> str:
    """The part a collected scenario belongs to.

    `ib_kind` is the kind its ib_build parameter names, if it has one. A
    scenario played once per build belongs to that build's part; one that
    upgrades the release to trunk belongs to trunk, since it fails only when
    trunk does something the release did not. One that plays the release build
    alone (ib_release) belongs to the release.
    """
    if "ib_build" in fixturenames:
        if ib_kind not in ("release", "trunk"):
            raise ValueError(f"an ib_build scenario with no build kind: {ib_kind!r}")
        return f"ib-{ib_kind}"
    if "ib_upgrade" in fixturenames:
        return "ib-trunk"
    if "ib_release" in fixturenames:
        return "ib-release"
    return "games"
