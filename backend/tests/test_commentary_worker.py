from __future__ import annotations

from threading import Event

from app import commentary_worker
from app.services.commentary_worker import CommentaryWorker


def test_commentary_worker_registers_shutdown_signals(monkeypatch):
    registered: dict[int, object] = {}
    captured: dict[str, Event] = {}

    def register_signal(signum, handler):
        registered[signum] = handler

    class FakeWorker:
        def __init__(self, _engine):
            pass

        def run_forever(self, stop_event):
            captured["stop_event"] = stop_event
            stop_event.set()

    monkeypatch.setattr(commentary_worker.signal, "signal", register_signal)
    monkeypatch.setattr(commentary_worker, "CommentaryWorker", FakeWorker)

    commentary_worker.main()

    assert commentary_worker.signal.SIGINT in registered
    assert commentary_worker.signal.SIGTERM in registered
    assert captured["stop_event"].is_set() is True


def test_commentary_worker_processes_until_stopped(monkeypatch):
    stop_event = Event()
    calls: list[bool] = []

    worker = CommentaryWorker(
        engine=None,  # type: ignore[arg-type]
        database_url="postgresql://unused",
        poll_interval_seconds=0.05,
    )

    monkeypatch.setattr(
        worker,
        "_listen_for_balls",
        lambda _stop: None,
    )

    def fake_run_once(*, backfill: bool = True) -> bool:
        calls.append(backfill)
        if len(calls) == 2:
            stop_event.set()
            return False
        return True

    monkeypatch.setattr(worker, "run_once", fake_run_once)
    worker.run_forever(stop_event)

    assert calls == [True, False]


def test_commentary_worker_respects_backfill_interval(monkeypatch):
    stop_event = Event()
    calls: list[bool] = []
    clock = iter([100.0, 101.0, 105.0, 111.0])

    worker = CommentaryWorker(
        engine=None,  # type: ignore[arg-type]
        database_url="postgresql://unused",
        poll_interval_seconds=0.01,
        backfill_interval_seconds=10.0,
    )

    monkeypatch.setattr(worker, "_listen_for_balls", lambda _stop: None)
    monkeypatch.setattr(
        "app.services.commentary_worker.time.monotonic",
        lambda: next(clock),
    )

    def fake_run_once(*, backfill: bool = True) -> bool:
        calls.append(backfill)
        if len(calls) == 4:
            stop_event.set()
        return False

    monkeypatch.setattr(worker, "run_once", fake_run_once)
    worker.run_forever(stop_event)

    # Runs on startup (100.0), skips idle polls (101.0, 105.0), runs again (111.0).
    assert calls == [True, False, False, True]
