"""The workflows' concurrency groups (common/homelab#66).

tests.yml cancels a PR's superseded run, and nothing else: a run on main, a
release or the live rig must never be cancelled or displaced by a newer one.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".gitea" / "workflows"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_tests_workflow_cancels_superseded_pr_runs():
    conc = _load("tests.yml")["concurrency"]
    assert conc["cancel-in-progress"] is True
    group = conc["group"]
    # PR runs share a group per PR number...
    assert "github.event_name == 'pull_request'" in group
    assert "github.event.pull_request.number" in group
    # ...and every other run gets one of its own, so a main push is never
    # cancelled, nor a queued main run replaced by the next.
    assert "github.run_id" in group
    assert "github.ref" not in group


@pytest.mark.parametrize("name", ["live-rig.yml", "release.yml"])
def test_rig_and_release_never_cancel_in_progress(name):
    doc = _load(name)
    groups = [doc.get("concurrency")] + [
        job.get("concurrency") for job in doc["jobs"].values()
    ]
    for conc in groups:
        if isinstance(conc, dict):
            assert conc.get("cancel-in-progress") in (None, False), name
