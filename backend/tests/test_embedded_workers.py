from __future__ import annotations

import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.core import config
from app.core.config import parse_bool_flag
from app.services import embedded_workers as embedded_workers_module
from app.services import simulator as simulator_module
from app.services.delivery_service import CompletedMatchError
from app.services.embedded_workers import EmbeddedWorkersRuntime
from app.services.simulator import CricketSimulator


class _RecordingWorker:
    def __init__(
        self,
        _engine,
        *,
        name: str,
        events: list[str],
        seen_events: dict[str, threading.Event],
        ready: dict[str, threading.Event],
    ) -> None:
        self._name = name
        self._events = events
        self._seen_events = seen_events
        self._ready = ready

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        assert stop_event is not None
        self._seen_events[self._name] = stop_event
        self._events.append(f"{self._name}:started")
        self._ready[self._name].set()
        stop_event.wait(timeout=2.0)
        self._events.append(f"{self._name}:stopped")


def test_parse_bool_flag_requires_explicit_true() -> None:
    assert parse_bool_flag("true") is True
    assert parse_bool_flag(" TRUE ") is True
    assert parse_bool_flag("True") is True
    for falsy in (None, "", "   ", "false", "0", "1", "yes", "on"):
        assert parse_bool_flag(falsy) is False


def test_compute_backoff_is_exponential_and_capped() -> None:
    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        initial_backoff_seconds=1.0,
        max_backoff_seconds=30.0,
    )
    assert [runtime._compute_backoff_seconds(i) for i in range(1, 8)] == [
        1.0,
        2.0,
        4.0,
        8.0,
        16.0,
        30.0,
        30.0,
    ]


def test_runtime_starts_both_daemon_workers_with_shared_stop_event_and_prevents_duplicates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    events: list[str] = []
    seen_events: dict[str, threading.Event] = {}
    ready = {"sim": threading.Event(), "comm": threading.Event()}

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=lambda eng: _RecordingWorker(
            eng, name="sim", events=events, seen_events=seen_events, ready=ready
        ),
        commentary_worker_factory=lambda eng: _RecordingWorker(
            eng, name="comm", events=events, seen_events=seen_events, ready=ready
        ),
        shutdown_timeout_seconds=2.0,
    )

    assert runtime.start() is True
    assert runtime.start() is False
    assert ready["sim"].wait(timeout=2.0)
    assert ready["comm"].wait(timeout=2.0)
    assert seen_events["sim"] is seen_events["comm"]
    assert seen_events["sim"] is runtime.stop_event
    assert runtime.is_running is True
    assert all(thread.daemon for thread in runtime._threads)

    runtime.stop()
    assert runtime.stop_event.is_set() is True
    assert runtime.is_running is False
    assert runtime.started is False
    assert "sim:stopped" in events
    assert "comm:stopped" in events

    runtime.stop()
    assert "Starting embedded workers" in caplog.text
    assert "Embedded workers stopped" in caplog.text
    assert "ignoring duplicate start" in caplog.text


def test_simulator_crashes_once_and_restarts_with_fresh_instance(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    sim_instances: list[object] = []
    sim_second_started = threading.Event()
    comm_ready = threading.Event()
    comm_restarts = 0

    class _SimWorker:
        def __init__(self, _engine, index: int) -> None:
            self.index = index

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            if self.index == 1:
                raise RuntimeError("boom simulator failure")
            sim_second_started.set()
            stop_event.wait(timeout=2.0)

    def _sim_factory(eng):
        idx = len(sim_instances) + 1
        worker = _SimWorker(eng, idx)
        sim_instances.append(worker)
        return worker

    class _HealthyCommentary:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            comm_ready.set()
            stop_event.wait(timeout=2.0)

    def _comm_factory(eng):
        nonlocal comm_restarts
        comm_restarts += 1
        return _HealthyCommentary(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
        initial_backoff_seconds=0.01,
        max_backoff_seconds=0.05,
    )

    runtime.start()
    assert comm_ready.wait(timeout=2.0)
    assert sim_second_started.wait(timeout=2.0)
    runtime.stop()

    assert len(sim_instances) == 2
    assert sim_instances[0] is not sim_instances[1]
    assert comm_restarts == 1
    assert "boom simulator failure" in caplog.text
    assert "restarted successfully" in caplog.text
    assert "Embedded workers stopped" in caplog.text


def test_commentary_exits_unexpectedly_and_restarts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    comm_instances: list[object] = []
    comm_second_started = threading.Event()
    sim_ready = threading.Event()

    class _CommWorker:
        def __init__(self, _engine, index: int) -> None:
            self.index = index

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            if self.index == 1:
                # Unexpected clean exit while stop_event is still unset.
                return
            comm_second_started.set()
            stop_event.wait(timeout=2.0)

    def _comm_factory(eng):
        idx = len(comm_instances) + 1
        worker = _CommWorker(eng, idx)
        comm_instances.append(worker)
        return worker

    class _HealthySim:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            sim_ready.set()
            stop_event.wait(timeout=2.0)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_HealthySim,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
        initial_backoff_seconds=0.01,
        max_backoff_seconds=0.05,
    )

    runtime.start()
    assert sim_ready.wait(timeout=2.0)
    assert comm_second_started.wait(timeout=2.0)
    runtime.stop()

    assert len(comm_instances) == 2
    assert comm_instances[0] is not comm_instances[1]
    assert "unexpected exit" in caplog.text
    assert "restarted successfully" in caplog.text


def test_worker_is_not_restarted_after_stop_event_is_set() -> None:
    sim_calls = 0
    comm_calls = 0
    ready = threading.Event()

    class _ExitOnStopWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            ready.set()
            stop_event.wait(timeout=2.0)

    def _sim_factory(eng):
        nonlocal sim_calls
        sim_calls += 1
        return _ExitOnStopWorker(eng)

    def _comm_factory(eng):
        nonlocal comm_calls
        comm_calls += 1
        return _ExitOnStopWorker(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
        initial_backoff_seconds=0.01,
        max_backoff_seconds=0.05,
    )
    runtime.start()
    assert ready.wait(timeout=2.0)
    runtime.stop()

    assert sim_calls == 1
    assert comm_calls == 1


def test_shutdown_interrupts_exponential_backoff_immediately() -> None:
    crashed = threading.Event()
    sim_calls = 0

    class _CrashOnce:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            crashed.set()
            raise RuntimeError("transient error")

    class _Healthy:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            stop_event.wait(timeout=5.0)

    def _sim_factory(eng):
        nonlocal sim_calls
        sim_calls += 1
        return _CrashOnce(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_Healthy,
        shutdown_timeout_seconds=2.0,
        # Long backoff to prove stop() interrupts wait immediately.
        initial_backoff_seconds=30.0,
        max_backoff_seconds=30.0,
    )
    runtime.start()
    assert crashed.wait(timeout=2.0)
    # Give supervisor a moment to enter stop_event.wait(30.0).
    time.sleep(0.05)

    started = time.monotonic()
    runtime.stop()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert sim_calls == 1
    assert runtime.is_running is False


def test_timed_out_supervisor_remains_visible_and_blocks_duplicate_start(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    release = threading.Event()
    factory_calls = 0

    class _StuckWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            release.wait(timeout=5.0)

    def _factory(eng):
        nonlocal factory_calls
        factory_calls += 1
        return _StuckWorker(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_factory,
        commentary_worker_factory=_factory,
        shutdown_timeout_seconds=0.05,
    )
    assert runtime.start() is True
    assert factory_calls == 2

    started = time.monotonic()
    runtime.stop()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert runtime.is_running is True
    assert runtime.started is True
    assert "shutdown incomplete" in caplog.text
    assert "Embedded workers stopped" not in caplog.text

    # Duplicate start during incomplete shutdown must NOT spawn new threads.
    assert runtime.start() is False
    assert factory_calls == 2

    # Once the stuck worker finally exits, state clears cleanly.
    release.set()
    for thread in list(runtime._threads):
        thread.join(timeout=2.0)
    assert runtime.is_running is False
    assert runtime.started is False


def test_runtime_respects_max_restarts_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    sim_calls = 0

    class _AlwaysCrash:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            raise RuntimeError("always fails")

    class _Healthy:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            stop_event.wait(timeout=2.0)

    def _sim_factory(eng):
        nonlocal sim_calls
        sim_calls += 1
        return _AlwaysCrash(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_Healthy,
        shutdown_timeout_seconds=2.0,
        initial_backoff_seconds=0.005,
        max_backoff_seconds=0.01,
        max_restarts=2,
    )
    runtime.start()
    deadline = time.monotonic() + 2.0
    while "reached max restart attempts (2)" not in caplog.text and time.monotonic() < deadline:
        time.sleep(0.01)
    runtime.stop()

    # 1 initial attempt + 2 restarts = 3 total instances.
    assert sim_calls == 3
    assert "reached max restart attempts (2)" in caplog.text


def test_runtime_cleans_up_first_worker_on_partial_startup_failure() -> None:
    sim_ready = threading.Event()
    sim_stopped = threading.Event()

    class _FirstWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            sim_ready.set()
            stop_event.wait(timeout=2.0)
            sim_stopped.set()

    def _failing_factory(_engine):
        assert sim_ready.wait(timeout=2.0)
        raise RuntimeError("commentary init failed")

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_FirstWorker,
        commentary_worker_factory=_failing_factory,
        shutdown_timeout_seconds=2.0,
    )

    with pytest.raises(RuntimeError, match="commentary init failed"):
        runtime.start()

    assert runtime.stop_event.is_set() is True
    assert sim_stopped.is_set() is True
    assert runtime.started is False
    assert runtime.is_running is False


def test_fastapi_lifespan_skips_workers_when_disabled(monkeypatch) -> None:
    constructed: list[object] = []

    class _UnexpectedRuntime:
        def __init__(self, _engine) -> None:
            constructed.append(self)

    monkeypatch.setattr(config, "RUN_EMBEDDED_WORKERS", False)
    monkeypatch.setattr(main_module, "EmbeddedWorkersRuntime", _UnexpectedRuntime)

    with TestClient(main_module.app) as client:
        assert client.get("/api/health").status_code == 200
        assert main_module.app.state.embedded_workers is None

    assert constructed == []


def test_fastapi_lifespan_starts_and_stops_embedded_workers_when_enabled(
    monkeypatch,
) -> None:
    lifecycle: list[str] = []

    class _FakeRuntime:
        def __init__(self, engine) -> None:
            self.engine = engine
            self.started = False
            lifecycle.append("init")

        def start(self) -> bool:
            self.started = True
            lifecycle.append("start")
            return True

        def stop(self) -> None:
            self.started = False
            lifecycle.append("stop")

    monkeypatch.setattr(config, "RUN_EMBEDDED_WORKERS", True)
    monkeypatch.setattr(main_module, "EmbeddedWorkersRuntime", _FakeRuntime)

    with TestClient(main_module.app) as client:
        assert client.get("/api/health").status_code == 200
        assert isinstance(main_module.app.state.embedded_workers, _FakeRuntime)
        assert lifecycle == ["init", "start"]

    assert main_module.app.state.embedded_workers is None
    assert lifecycle == ["init", "start", "stop"]


def test_concurrent_duplicate_start_during_startup_is_rejected_and_both_tracked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    entered_comm_factory = threading.Event()
    allow_comm_factory = threading.Event()
    sim_ready = threading.Event()
    comm_ready = threading.Event()
    sim_calls = 0
    comm_calls = 0

    class _ManagedWorker:
        def __init__(self, ready: threading.Event) -> None:
            self._ready = ready

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            self._ready.set()
            stop_event.wait(timeout=2.0)

    def _sim_factory(_eng):
        nonlocal sim_calls
        sim_calls += 1
        return _ManagedWorker(sim_ready)

    def _comm_factory(_eng):
        nonlocal comm_calls
        comm_calls += 1
        entered_comm_factory.set()
        assert allow_comm_factory.wait(timeout=2.0)
        return _ManagedWorker(comm_ready)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
    )

    results: dict[str, bool] = {}

    def _first_start() -> None:
        results["first"] = runtime.start()

    first_thread = threading.Thread(target=_first_start)
    first_thread.start()

    assert entered_comm_factory.wait(timeout=2.0)
    # First start is mid-flight (simulator already started, commentary pending).
    assert runtime._starting is True
    results["second"] = runtime.start()
    allow_comm_factory.set()
    first_thread.join(timeout=2.0)

    assert results == {"first": True, "second": False}
    assert runtime._starting is False
    assert sim_calls == 1
    assert comm_calls == 1
    assert sim_ready.is_set() is True
    assert comm_ready.is_set() is True
    assert len(runtime._threads) == 2
    assert {t.name for t in runtime._threads} == {
        "krikbuzz-embedded-simulator",
        "krikbuzz-embedded-commentary",
    }
    assert "startup already in progress" in caplog.text

    runtime.stop()
    assert runtime.is_running is False
    assert runtime.started is False


def test_start_succeeds_after_all_previous_supervisors_terminate() -> None:
    generation = 0
    second_gen_ready = {
        "sim": threading.Event(),
        "comm": threading.Event(),
    }

    class _ExitingGen1Worker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            # Immediately exit without exception to exhaust max_restarts=0.
            return

    class _BlockingGen2Worker:
        def __init__(self, _engine, label: str) -> None:
            self._label = label

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            second_gen_ready[self._label].set()
            stop_event.wait(timeout=2.0)

    def _sim_factory(eng):
        if generation == 1:
            return _ExitingGen1Worker(eng)
        return _BlockingGen2Worker(eng, "sim")

    def _comm_factory(eng):
        if generation == 1:
            return _ExitingGen1Worker(eng)
        return _BlockingGen2Worker(eng, "comm")

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
        max_restarts=0,
    )

    generation = 1
    assert runtime.start() is True
    first_threads = list(runtime._threads)
    for thread in first_threads:
        thread.join(timeout=2.0)
        assert not thread.is_alive()

    # Even before calling stop(), stale _started state must NOT block restart.
    generation = 2
    assert runtime._started is True
    assert runtime.start() is True
    assert second_gen_ready["sim"].wait(timeout=2.0)
    assert second_gen_ready["comm"].wait(timeout=2.0)
    assert len(runtime._threads) == 2

    runtime.stop()
    assert runtime.is_running is False
    assert runtime.started is False


def test_stop_while_commentary_factory_blocked_prevents_commentary_launch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    entered_comm_factory = threading.Event()
    allow_comm_factory = threading.Event()
    sim_ready = threading.Event()
    sim_stopped = threading.Event()
    comm_ran = threading.Event()
    comm_factory_calls = 0

    class _SimWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            sim_ready.set()
            stop_event.wait(timeout=2.0)
            sim_stopped.set()

    class _CommWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            comm_ran.set()
            stop_event.wait(timeout=2.0)

    def _comm_factory(eng):
        nonlocal comm_factory_calls
        comm_factory_calls += 1
        entered_comm_factory.set()
        assert allow_comm_factory.wait(timeout=2.0)
        return _CommWorker(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_SimWorker,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
    )

    results: dict[str, bool] = {}

    def _run_start() -> None:
        results["start"] = runtime.start()

    start_thread = threading.Thread(target=_run_start)
    stop_thread = threading.Thread(target=runtime.stop)

    start_thread.start()
    assert sim_ready.wait(timeout=2.0)
    assert entered_comm_factory.wait(timeout=2.0)

    stop_thread.start()
    # Wait until stop() has signaled the active stop_event while waiting on startup.
    assert runtime.stop_event.wait(timeout=2.0)
    assert stop_thread.is_alive() is True

    allow_comm_factory.set()
    start_thread.join(timeout=2.0)
    stop_thread.join(timeout=2.0)

    assert not start_thread.is_alive()
    assert not stop_thread.is_alive()
    assert results == {"start": False}
    assert comm_factory_calls == 1
    assert comm_ran.is_set() is False
    assert sim_stopped.is_set() is True
    assert runtime._starting is False
    assert runtime.is_running is False
    assert runtime.started is False
    assert "startup interrupted by shutdown" in caplog.text
    assert "Embedded workers stopped" in caplog.text


def test_stop_after_simulator_launch_before_commentary_factory_skips_commentary(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    sim_stopped = threading.Event()
    comm_factory_called = threading.Event()
    comm_ran = threading.Event()
    triggered: list[bool] = []
    start_thread_holder: list[threading.Thread] = []
    stop_thread_holder: list[threading.Thread] = []

    class _SimWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            stop_event.wait(timeout=2.0)
            sim_stopped.set()

    class _CommWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            comm_ran.set()

    def _comm_factory(eng):
        comm_factory_called.set()
        return _CommWorker(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_SimWorker,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=2.0,
    )

    real_event_cls = threading.Event

    class _InterceptEvent(real_event_cls):  # type: ignore[valid-type,misc]
        def is_set(self) -> bool:
            if (
                not triggered
                and start_thread_holder
                and threading.current_thread() is start_thread_holder[0]
                and len(runtime._threads) == 1
            ):
                triggered.append(True)
                stop_thread = threading.Thread(target=runtime.stop)
                stop_thread_holder.append(stop_thread)
                stop_thread.start()
                assert self.wait(timeout=2.0)
            return super().is_set()

    monkeypatch.setattr(embedded_workers_module.threading, "Event", _InterceptEvent)

    results: dict[str, bool] = {}

    def _run_start() -> None:
        results["start"] = runtime.start()

    start_thread = threading.Thread(target=_run_start)
    start_thread_holder.append(start_thread)
    start_thread.start()

    start_thread.join(timeout=2.0)
    assert len(stop_thread_holder) == 1
    stop_thread_holder[0].join(timeout=2.0)

    assert not start_thread.is_alive()
    assert not stop_thread_holder[0].is_alive()
    assert triggered == [True]
    assert results == {"start": False}
    assert comm_factory_called.is_set() is False
    assert comm_ran.is_set() is False
    assert sim_stopped.is_set() is True
    assert runtime._starting is False
    assert runtime.is_running is False
    assert runtime.started is False
    assert "startup interrupted by shutdown" in caplog.text
    assert "Embedded workers stopped" in caplog.text


def test_stop_timeout_during_blocked_startup_reports_incomplete_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    entered_comm_factory = threading.Event()
    allow_comm_factory = threading.Event()
    sim_stopped = threading.Event()
    comm_ran = threading.Event()

    class _SimWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            stop_event.wait(timeout=2.0)
            sim_stopped.set()

    class _CommWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, _stop_event: threading.Event | None = None) -> None:
            comm_ran.set()

    def _comm_factory(eng):
        entered_comm_factory.set()
        assert allow_comm_factory.wait(timeout=2.0)
        return _CommWorker(eng)

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_SimWorker,
        commentary_worker_factory=_comm_factory,
        shutdown_timeout_seconds=0.05,
    )

    results: dict[str, bool] = {}

    def _run_start() -> None:
        results["start"] = runtime.start()

    start_thread = threading.Thread(target=_run_start)
    start_thread.start()
    assert entered_comm_factory.wait(timeout=2.0)

    started = time.monotonic()
    runtime.stop()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert runtime._starting is True
    assert runtime.started is True
    assert "shutdown incomplete" in caplog.text
    assert "startup did not finish" in caplog.text
    assert "Embedded workers stopped" not in caplog.text

    allow_comm_factory.set()
    start_thread.join(timeout=2.0)

    assert not start_thread.is_alive()
    assert results == {"start": False}
    assert comm_ran.is_set() is False
    assert sim_stopped.is_set() is True
    assert runtime._starting is False
    assert runtime.is_running is False
    assert runtime.started is False


def test_stop_waiting_on_startup_does_not_deadlock_when_factory_raises() -> None:
    entered_comm_factory = threading.Event()
    allow_comm_factory_fail = threading.Event()
    sim_ready = threading.Event()
    sim_stopped = threading.Event()
    captured_errors: list[BaseException] = []

    class _SimWorker:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            sim_ready.set()
            stop_event.wait(timeout=2.0)
            sim_stopped.set()

    def _failing_comm_factory(_eng):
        entered_comm_factory.set()
        assert allow_comm_factory_fail.wait(timeout=2.0)
        raise RuntimeError("commentary exploded during concurrent stop")

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_SimWorker,
        commentary_worker_factory=_failing_comm_factory,
        shutdown_timeout_seconds=2.0,
    )

    def _run_start() -> None:
        try:
            runtime.start()
        except BaseException as exc:
            captured_errors.append(exc)

    start_thread = threading.Thread(target=_run_start)
    stop_thread = threading.Thread(target=runtime.stop)

    start_thread.start()
    assert sim_ready.wait(timeout=2.0)
    assert entered_comm_factory.wait(timeout=2.0)

    stop_thread.start()
    assert runtime.stop_event.wait(timeout=2.0)
    allow_comm_factory_fail.set()

    start_thread.join(timeout=2.0)
    stop_thread.join(timeout=2.0)

    assert not start_thread.is_alive()
    assert not stop_thread.is_alive()
    assert len(captured_errors) == 1
    assert isinstance(captured_errors[0], RuntimeError)
    assert "commentary exploded during concurrent stop" in str(captured_errors[0])
    assert sim_stopped.is_set() is True
    assert runtime._starting is False
    assert runtime.is_running is False
    assert runtime.started is False


def test_embedded_simulator_completed_match_stays_idle_without_restarting(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from contextlib import contextmanager

    caplog.set_level(logging.INFO)
    lock_released = threading.Event()
    comm_ready = threading.Event()
    comm_stopped = threading.Event()
    sim_factory_calls = 0
    lock_acquisitions = 0

    @contextmanager
    def fake_lock(_engine):
        nonlocal lock_acquisitions
        lock_acquisitions += 1
        try:
            yield object()
        finally:
            lock_released.set()

    def fake_run_locked(_self, _connection, _stop_event: threading.Event) -> None:
        raise CompletedMatchError("match 'demo' is completed")

    monkeypatch.setattr(simulator_module, "simulator_lock", fake_lock)
    monkeypatch.setattr(CricketSimulator, "_run_locked", fake_run_locked)

    def _sim_factory(eng):
        nonlocal sim_factory_calls
        sim_factory_calls += 1
        return CricketSimulator(eng, interval_seconds=0.01)

    class _HealthyCommentary:
        def __init__(self, _engine) -> None:
            pass

        def run_forever(self, stop_event: threading.Event | None = None) -> None:
            assert stop_event is not None
            comm_ready.set()
            stop_event.wait(timeout=2.0)
            comm_stopped.set()

    runtime = EmbeddedWorkersRuntime(
        engine=None,  # type: ignore[arg-type]
        simulator_factory=_sim_factory,
        commentary_worker_factory=_HealthyCommentary,
        shutdown_timeout_seconds=2.0,
        initial_backoff_seconds=0.01,
        max_backoff_seconds=0.05,
    )

    assert runtime.start() is True
    assert comm_ready.wait(timeout=2.0)
    assert lock_released.wait(timeout=2.0)
    deadline = time.monotonic() + 2.0
    while "Demo match has completed" not in caplog.text and time.monotonic() < deadline:
        time.sleep(0.01)

    # Wait longer than the restart backoff to prove no restarts occur.
    time.sleep(0.08)

    assert runtime.is_running is True
    assert sim_factory_calls == 1
    assert lock_acquisitions == 1
    assert "Demo match has completed" in caplog.text
    assert "unexpected exit" not in caplog.text
    assert "restarting" not in caplog.text

    runtime.stop()

    assert comm_stopped.is_set() is True
    assert runtime.is_running is False
    assert runtime.started is False
    assert sim_factory_calls == 1
    assert "Embedded workers stopped" in caplog.text
