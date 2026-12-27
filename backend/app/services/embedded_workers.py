from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from sqlalchemy import Engine

from app.services.commentary_worker import CommentaryWorker
from app.services.simulator import CricketSimulator


logger = logging.getLogger(__name__)

DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 5.0
DEFAULT_INITIAL_BACKOFF_SECONDS = 1.0
DEFAULT_MAX_BACKOFF_SECONDS = 30.0
DEFAULT_MAX_RESTARTS = 10


class BackgroundWorker(Protocol):
    def run_forever(self, stop_event: threading.Event | None = None) -> None: ...


WorkerFactory = Callable[[Engine], BackgroundWorker]


class EmbeddedWorkersRuntime:
    """Manage supervised simulator and commentary daemon threads in one process.

    Intended strictly for single-process deployments (one Uvicorn worker) where
    separate background worker dynos are unavailable.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        simulator_factory: WorkerFactory = CricketSimulator,
        commentary_worker_factory: WorkerFactory = CommentaryWorker,
        shutdown_timeout_seconds: float = DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
        initial_backoff_seconds: float = DEFAULT_INITIAL_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
        max_restarts: int = DEFAULT_MAX_RESTARTS,
    ) -> None:
        if shutdown_timeout_seconds <= 0:
            raise ValueError("shutdown_timeout_seconds must be positive")
        if initial_backoff_seconds <= 0:
            raise ValueError("initial_backoff_seconds must be positive")
        if max_backoff_seconds < initial_backoff_seconds:
            raise ValueError(
                "max_backoff_seconds must be >= initial_backoff_seconds"
            )
        if max_restarts < 0:
            raise ValueError("max_restarts cannot be negative")

        self._engine = engine
        self._simulator_factory = simulator_factory
        self._commentary_worker_factory = commentary_worker_factory
        self._shutdown_timeout_seconds = shutdown_timeout_seconds
        self._initial_backoff_seconds = initial_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._max_restarts = max_restarts
        self._lock = threading.Lock()
        self._state_changed = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._starting = False
        self._started = False

    def _prune_dead_threads_locked(self) -> list[threading.Thread]:
        alive_threads = [thread for thread in self._threads if thread.is_alive()]
        self._threads[:] = alive_threads
        if not self._starting and not alive_threads:
            self._started = False
        return alive_threads

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    @property
    def is_running(self) -> bool:
        with self._lock:
            return any(thread.is_alive() for thread in self._threads)

    @property
    def started(self) -> bool:
        with self._lock:
            self._prune_dead_threads_locked()
            return self._started

    def _compute_backoff_seconds(self, attempt: int) -> float:
        return min(
            self._max_backoff_seconds,
            self._initial_backoff_seconds * (2 ** (attempt - 1)),
        )

    def _supervise_worker(
        self,
        name: str,
        factory: WorkerFactory,
        stop_event: threading.Event,
        initial_worker: BackgroundWorker,
    ) -> None:
        logger.info("Embedded worker %s supervisor started", name)
        worker: BackgroundWorker | None = initial_worker
        restarts = 0
        try:
            while not stop_event.is_set():
                reason = "unexpected exit"
                try:
                    if worker is None:
                        logger.info(
                            "Embedded worker %s restarting with fresh instance "
                            "(attempt %d/%d)",
                            name,
                            restarts,
                            self._max_restarts,
                        )
                        worker = factory(self._engine)
                        logger.info(
                            "Embedded worker %s restarted successfully "
                            "(attempt %d/%d)",
                            name,
                            restarts,
                            self._max_restarts,
                        )
                    else:
                        logger.info("Embedded worker %s started", name)

                    worker.run_forever(stop_event)
                except Exception:
                    reason = "unexpected exception"
                    logger.exception(
                        "Embedded worker %s raised an unexpected exception",
                        name,
                    )
                finally:
                    # Always discard the previous instance before any restart.
                    worker = None

                if stop_event.is_set():
                    break

                restarts += 1
                if restarts > self._max_restarts:
                    logger.error(
                        "Embedded worker %s reached max restart attempts (%d) "
                        "after %s; stopping supervisor",
                        name,
                        self._max_restarts,
                        reason,
                    )
                    break

                backoff = self._compute_backoff_seconds(restarts)
                logger.warning(
                    "Embedded worker %s stopped due to %s while running; "
                    "restarting in %.2fs (attempt %d/%d)",
                    name,
                    reason,
                    backoff,
                    restarts,
                    self._max_restarts,
                )
                if stop_event.wait(backoff):
                    break
        finally:
            logger.info("Embedded worker %s exited", name)

    def _join_tracked_threads(
        self, stop_event: threading.Event, deadline: float
    ) -> list[threading.Thread]:
        stop_event.set()
        while True:
            with self._lock:
                threads = [t for t in self._threads if t.is_alive()]
            if not threads:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            for thread in threads:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(timeout=remaining)
            # Re-check in case another thread registered just before _starting cleared.
            with self._lock:
                still_starting = self._starting
                if not still_starting:
                    break

        with self._lock:
            return self._prune_dead_threads_locked()

    def start(self) -> bool:
        """Start both supervised daemon workers once.

        Returns False if startup is already in progress, workers are still
        running, a prior shutdown has not yet terminated all supervisors, or
        shutdown was requested during startup.
        """
        with self._state_changed:
            if self._starting:
                logger.warning(
                    "Embedded workers startup already in progress; "
                    "ignoring duplicate start"
                )
                return False

            alive_threads = self._prune_dead_threads_locked()
            if alive_threads:
                logger.warning(
                    "Embedded workers already running or shutdown incomplete; "
                    "ignoring duplicate start"
                )
                return False

            stop_event = threading.Event()
            self._stop_event = stop_event
            self._starting = True
            self._started = True
            self._threads.clear()

        logger.info("Starting embedded workers (simulator, commentary)")
        interrupted = False
        try:
            worker_specs = (
                ("krikbuzz-embedded-simulator", self._simulator_factory),
                ("krikbuzz-embedded-commentary", self._commentary_worker_factory),
            )
            for thread_name, factory in worker_specs:
                if stop_event.is_set():
                    interrupted = True
                    break

                initial_worker = factory(self._engine)

                with self._state_changed:
                    if stop_event.is_set():
                        interrupted = True
                        break
                    thread = threading.Thread(
                        target=self._supervise_worker,
                        args=(thread_name, factory, stop_event, initial_worker),
                        name=thread_name,
                        daemon=True,
                    )
                    # Start and register atomically under the condition lock so
                    # stop() can never miss a newly launched supervisor thread.
                    thread.start()
                    self._threads.append(thread)
        except Exception:
            logger.exception(
                "Embedded worker startup failed; shutting down started workers"
            )
            deadline = time.monotonic() + self._shutdown_timeout_seconds
            self._join_tracked_threads(stop_event, deadline)
            with self._state_changed:
                self._starting = False
                self._prune_dead_threads_locked()
                self._state_changed.notify_all()
            raise

        if interrupted:
            logger.info(
                "Embedded worker startup interrupted by shutdown; "
                "cleaning up started workers"
            )
            deadline = time.monotonic() + self._shutdown_timeout_seconds
            self._join_tracked_threads(stop_event, deadline)
            with self._state_changed:
                self._starting = False
                self._prune_dead_threads_locked()
                self._state_changed.notify_all()
            return False

        with self._state_changed:
            was_stopped = stop_event.is_set()
            self._starting = False
            self._state_changed.notify_all()

        return not was_stopped

    def stop(self) -> None:
        """Signal shutdown, wait for in-progress startup, and join supervisors."""
        with self._state_changed:
            stop_event = self._stop_event
            was_started = self._started or self._starting
            has_threads = bool(self._threads)

            if not was_started and not has_threads:
                return

            logger.info("Stopping embedded workers")
            stop_event.set()
            deadline = time.monotonic() + self._shutdown_timeout_seconds

            while self._starting:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._state_changed.wait(timeout=remaining)

            startup_still_running = self._starting

        alive_threads = self._join_tracked_threads(stop_event, deadline)

        if startup_still_running or alive_threads:
            for thread in alive_threads:
                logger.warning(
                    "Embedded worker %s did not stop within %.2fs",
                    thread.name,
                    self._shutdown_timeout_seconds,
                )
            if startup_still_running:
                logger.warning(
                    "Embedded workers shutdown incomplete; startup did not "
                    "finish within %.2fs",
                    self._shutdown_timeout_seconds,
                )
            else:
                logger.warning(
                    "Embedded workers shutdown incomplete; %d thread(s) still alive",
                    len(alive_threads),
                )
            return

        logger.info("Embedded workers stopped")
