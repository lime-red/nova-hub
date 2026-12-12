"""Releasing the processing lock starts the pass an upload queued (#251)."""
from backend.services import processing_service
from backend.services.game_reset import perform


def _held(monkeypatch, rerun):
    started = []
    monkeypatch.setattr(processing_service, "_rerun", rerun)
    monkeypatch.setattr(processing_service, "trigger_processing", lambda: started.append(1))
    assert processing_service._processing_lock.acquire(blocking=False)
    return started


def test_an_upload_while_held_is_processed_on_release(monkeypatch):
    started = _held(monkeypatch, rerun=True)
    perform._release_lock()
    assert started == [1]
    assert not processing_service._processing_lock.locked()


def test_nothing_queued_starts_nothing(monkeypatch):
    started = _held(monkeypatch, rerun=False)
    perform._release_lock()
    assert started == []
    assert not processing_service._processing_lock.locked()
