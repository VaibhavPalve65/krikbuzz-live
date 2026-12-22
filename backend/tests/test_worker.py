from __future__ import annotations

from threading import Event

from app import worker


def test_worker_registers_shutdown_signals_and_forwards_stop_event(monkeypatch):
    registered: dict[int, object] = {}
    captured: dict[str, Event] = {}

    def register_signal(signum, handler):
        registered[signum] = handler

    class FakeSimulator:
        def __init__(self, _engine):
            pass

        def run_forever(self, stop_event):
            captured["stop_event"] = stop_event
            stop_event.set()

    monkeypatch.setattr(worker.signal, "signal", register_signal)
    monkeypatch.setattr(worker, "CricketSimulator", FakeSimulator)

    worker.main()

    assert worker.signal.SIGINT in registered
    assert worker.signal.SIGTERM in registered
    assert captured["stop_event"].is_set() is True
