"""deploy/ci/gate.py: the release gate's verdict from commit statuses (#239)."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "release_gate", Path(__file__).resolve().parents[1] / "deploy" / "ci" / "gate.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def status(job, state, at, event="push"):
    # As gitea names them: "<workflow> / <job> (<event>)".
    return {"context": f"tests / {job} ({event})", "status": state, "updated_at": at}


def green(at="2026-12-12T03:10:00Z"):
    return [status("unit", "success", at), status("frontend", "success", at)]


def test_all_green_opens():
    assert gate.evaluate(green())[0] == "open"


def test_newest_result_wins_over_older_pending():
    statuses = green() + [status("frontend", "pending", "2026-12-12T03:00:00Z")]
    assert gate.evaluate(statuses)[0] == "open"


def test_a_running_job_is_pending():
    statuses = [status("unit", "pending", "2026-12-12T03:11:00Z"),
                status("frontend", "success", "2026-12-12T03:10:00Z")]
    state, reasons = gate.evaluate(statuses)
    assert state == "pending"
    assert reasons == ["unit: pending"]


def test_a_failure_closes_even_while_others_run():
    statuses = [status("unit", "failure", "2026-12-12T03:10:00Z"),
                status("frontend", "pending", "2026-12-12T03:10:00Z")]
    state, reasons = gate.evaluate(statuses)
    assert state == "closed"
    assert "unit: failure" in reasons


def test_a_rerun_that_passed_replaces_the_failure():
    statuses = green() + [status("unit", "failure", "2026-12-12T03:00:00Z")]
    assert gate.evaluate(statuses)[0] == "open"


def test_nothing_reported_yet_is_pending():
    assert gate.evaluate([])[0] == "pending"


def test_a_missing_job_closes():
    state, reasons = gate.evaluate([status("unit", "success", "2026-12-12T03:10:00Z")])
    assert state == "closed"
    assert any("frontend" in r for r in reasons)


def test_other_workflows_and_events_are_ignored_or_folded():
    statuses = [status("unit", "success", "2026-12-12T03:10:00Z", "pull_request"),
                status("frontend", "success", "2026-12-12T03:10:00Z"),
                {"context": "live-rig / rig (schedule)", "status": "failure",
                 "updated_at": "2026-12-12T03:12:00Z"}]
    assert gate.evaluate(statuses)[0] == "open"


def test_the_real_contexts_of_a_merged_pr():
    # PR #250's statuses as gitea returned them, 2026-12-12.
    statuses = [
        {"context": "tests / unit (pull_request)", "status": "success",
         "updated_at": "2026-12-12T02:49:35Z"},
        {"context": "tests / frontend (pull_request)", "status": "success",
         "updated_at": "2026-12-12T02:49:46Z"},
    ]
    assert gate.evaluate(statuses) == ("open", ["frontend", "unit"])
