from __future__ import annotations

import json
import threading
from collections.abc import Callable

import psycopg
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DATABASE_URL
from app.realtime.events import (
    CHAT_NOTIFICATION_CHANNEL,
    COMMENTARY_NOTIFICATION_CHANNEL,
    DELIVERY_NOTIFICATION_CHANNEL,
)


NotificationHandler = Callable[[dict[str, object]], None]


def _psycopg_url(database_url: str) -> str:
    url = make_url(database_url)
    if "+" in url.drivername:
        url = url.set(drivername=url.drivername.split("+", 1)[0])
    return url.render_as_string(hide_password=False)


class DeliveryNotificationListener:
    """Dedicated blocking PostgreSQL LISTEN connection in a daemon thread."""

    def __init__(
        self,
        on_notification: NotificationHandler,
        on_reconnect: Callable[[], None],
        *,
        database_url: str = DATABASE_URL,
        reconnect_delay: float = 1.0,
    ) -> None:
        self._on_notification = on_notification
        self._on_reconnect = on_reconnect
        self._database_url = database_url
        self._reconnect_delay = reconnect_delay
        self._stop_event = threading.Event()
        self._connection_lock = threading.Lock()
        self._connection: psycopg.Connection | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="krikbuzz-delivery-listener",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._connection_lock:
            connection = self._connection
        if connection is not None:
            try:
                connection.close()
            except psycopg.Error:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            connection: psycopg.Connection | None = None
            try:
                connection = psycopg.connect(
                    _psycopg_url(self._database_url), autocommit=True
                )
                with self._connection_lock:
                    self._connection = connection
                connection.execute(f"LISTEN {DELIVERY_NOTIFICATION_CHANNEL}")
                connection.execute(f"LISTEN {CHAT_NOTIFICATION_CHANNEL}")
                connection.execute(f"LISTEN {COMMENTARY_NOTIFICATION_CHANNEL}")
                self._on_reconnect()
                # psycopg's notifies() generator ends normally when its
                # timeout expires. Re-enter it on the same connection so an
                # idle channel never causes a reconnect or reconciliation.
                while not self._stop_event.is_set():
                    for notification in connection.notifies(timeout=1.0):
                        if self._stop_event.is_set():
                            break
                        try:
                            payload = json.loads(notification.payload)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(payload, dict):
                            continue
                        payload["_channel"] = notification.channel
                        self._on_notification(payload)
            except (
                psycopg.Error,
                OSError,
                SQLAlchemyError,
            ):
                if not self._stop_event.wait(self._reconnect_delay):
                    continue
            finally:
                with self._connection_lock:
                    if self._connection is connection:
                        self._connection = None
                if connection is not None:
                    try:
                        connection.close()
                    except psycopg.Error:
                        pass
