from __future__ import annotations

import threading

import psycopg

from app.realtime.listener import DeliveryNotificationListener


class _IdleConnection:
    def __init__(self, stop_event: threading.Event) -> None:
        self.stop_event = stop_event
        self.notifies_calls = 0
        self.closed = False

    def execute(self, _sql):
        pass

    def notifies(self, *, timeout):
        assert timeout == 1.0
        self.notifies_calls += 1
        if self.notifies_calls == 3:
            self.stop_event.set()
        return iter(())

    def close(self):
        self.closed = True


def test_idle_timeouts_keep_the_same_listener_connection(monkeypatch) -> None:
    connections: list[_IdleConnection] = []
    reconnects = 0

    def connect(*_args, **_kwargs):
        connection = _IdleConnection(listener._stop_event)
        connections.append(connection)
        return connection

    def on_reconnect():
        nonlocal reconnects
        reconnects += 1

    listener = DeliveryNotificationListener(
        lambda _payload: None,
        on_reconnect,
        database_url="postgresql://unused",
    )
    monkeypatch.setattr("app.realtime.listener.psycopg.connect", connect)
    listener.start()
    listener._thread.join(timeout=2.0)

    assert len(connections) == 1
    assert connections[0].notifies_calls == 3
    assert reconnects == 1
    listener.stop()


class _DisconnectingConnection:
    def __init__(self, stop_event: threading.Event, first: bool) -> None:
        self.stop_event = stop_event
        self.first = first
        self.closed = False

    def execute(self, _sql):
        pass

    def notifies(self, *, timeout):
        if self.first:
            raise psycopg.OperationalError("connection dropped")
        self.stop_event.set()
        return iter(())

    def close(self):
        self.closed = True


def test_actual_disconnect_reconnects_and_reconciles(monkeypatch) -> None:
    connections: list[_DisconnectingConnection] = []
    reconnects = 0

    def connect(*_args, **_kwargs):
        connection = _DisconnectingConnection(
            listener._stop_event, first=not connections
        )
        connections.append(connection)
        return connection

    def on_reconnect():
        nonlocal reconnects
        reconnects += 1

    listener = DeliveryNotificationListener(
        lambda _payload: None,
        on_reconnect,
        database_url="postgresql://unused",
        reconnect_delay=0.0,
    )
    monkeypatch.setattr("app.realtime.listener.psycopg.connect", connect)
    listener.start()
    listener._thread.join(timeout=2.0)

    assert len(connections) == 2
    assert reconnects == 2
    listener.stop()


def test_listener_shutdown_closes_connection_and_joins_thread(monkeypatch) -> None:
    connected = threading.Event()
    closed = threading.Event()

    class BlockingConnection:
        def execute(self, _sql):
            connected.set()

        def notifies(self, *, timeout):
            closed.wait(timeout=2.0)
            return iter(())

        def close(self):
            closed.set()

    connection = BlockingConnection()
    monkeypatch.setattr(
        "app.realtime.listener.psycopg.connect",
        lambda *_args, **_kwargs: connection,
    )
    listener = DeliveryNotificationListener(
        lambda _payload: None,
        lambda: None,
        database_url="postgresql://unused",
    )
    listener.start()
    assert connected.wait(timeout=1.0)
    listener.stop()

    assert closed.is_set()
    assert listener._thread is None
