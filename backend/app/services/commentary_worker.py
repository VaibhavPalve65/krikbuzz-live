from __future__ import annotations

import threading
import time
from collections.abc import Callable

import psycopg
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.core.config import DATABASE_URL
from app.realtime.events import DELIVERY_NOTIFICATION_CHANNEL
from app.realtime.listener import _psycopg_url
from app.services.commentary_service import process_one_commentary_job


class CommentaryWorker:
    """Asynchronous, restart-safe worker generating AI ball commentary."""

    def __init__(
        self,
        engine: Engine,
        *,
        database_url: str = DATABASE_URL,
        poll_interval_seconds: float = 1.0,
        backfill_interval_seconds: float = 5.0,
        generator: Callable[[dict[str, object]], object] | None = None,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if backfill_interval_seconds <= 0:
            raise ValueError("backfill_interval_seconds must be positive")
        self.engine = engine
        self._database_url = database_url
        self._poll_interval_seconds = poll_interval_seconds
        self._backfill_interval_seconds = backfill_interval_seconds
        self._generator = generator
        self._session_factory = sessionmaker(
            bind=engine, expire_on_commit=False, autoflush=False
        )
        self._wakeup = threading.Event()
        self._connection_lock = threading.Lock()
        self._listener_connection: psycopg.Connection | None = None

    def notify_wakeup(self) -> None:
        self._wakeup.set()

    def run_once(self, *, backfill: bool = True) -> bool:
        """Process at most one available commentary job."""
        return process_one_commentary_job(
            self._session_factory,
            generator=self._generator,
            backfill=backfill,
        )

    def _listen_for_balls(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            connection: psycopg.Connection | None = None
            try:
                connection = psycopg.connect(
                    _psycopg_url(self._database_url), autocommit=True
                )
                with self._connection_lock:
                    self._listener_connection = connection
                connection.execute(f"LISTEN {DELIVERY_NOTIFICATION_CHANNEL}")
                self._wakeup.set()
                while not stop_event.is_set():
                    for _notification in connection.notifies(timeout=1.0):
                        if stop_event.is_set():
                            break
                        self._wakeup.set()
            except (psycopg.Error, OSError):
                if stop_event.wait(self._poll_interval_seconds):
                    return
            finally:
                with self._connection_lock:
                    if self._listener_connection is connection:
                        self._listener_connection = None
                if connection is not None:
                    try:
                        connection.close()
                    except psycopg.Error:
                        pass

    def _close_listener(self) -> None:
        with self._connection_lock:
            connection = self._listener_connection
        if connection is not None:
            try:
                connection.close()
            except psycopg.Error:
                pass

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop_event = stop_event or threading.Event()
        listener_thread = threading.Thread(
            target=self._listen_for_balls,
            args=(stop_event,),
            name="krikbuzz-commentary-listener",
            daemon=True,
        )
        listener_thread.start()
        last_backfill_at = float("-inf")
        try:
            while not stop_event.is_set():
                self._wakeup.clear()
                now = time.monotonic()
                should_backfill = (
                    now - last_backfill_at
                ) >= self._backfill_interval_seconds
                try:
                    if should_backfill:
                        last_backfill_at = now
                    processed = self.run_once(backfill=should_backfill)
                    if processed:
                        continue
                except SQLAlchemyError:
                    if stop_event.wait(self._poll_interval_seconds):
                        return
                    continue

                self._wakeup.wait(timeout=self._poll_interval_seconds)
        finally:
            self._close_listener()
            listener_thread.join(timeout=2.0)
