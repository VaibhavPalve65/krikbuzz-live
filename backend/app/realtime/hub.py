from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Ball, Match
from app.realtime.events import ball_event
from app.realtime.listener import DeliveryNotificationListener


QUEUE_SIZE = 256
QUEUE_OVERFLOW = object()
RECONCILE = object()
HISTORY_PAGE_SIZE = 256


@dataclass(eq=False)
class DeliverySubscription:
    match_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[object] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE)
    )
    last_sent_seq: int = 0
    last_queued_seq: int = 0
    reconcile_pending: bool = False
    closed: bool = False
    cleanup_complete: bool = False

    def enqueue(self, event: dict[str, object]) -> None:
        if (
            self.closed
            or self.reconcile_pending
            or event["match_id"] != self.match_id
        ):
            return
        sequence = int(event["seq"])
        if sequence <= self.last_queued_seq:
            return
        if self.queue.full():
            self.closed = True
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(QUEUE_OVERFLOW)
            return
        self.last_queued_seq = sequence
        self.queue.put_nowait(event)

    def mark_sent(self, sequence: int) -> None:
        self.last_sent_seq = max(self.last_sent_seq, sequence)
        self.last_queued_seq = max(self.last_queued_seq, sequence)

    def request_reconcile(self) -> None:
        if self.closed:
            return
        self.reconcile_pending = True
        self.last_queued_seq = self.last_sent_seq
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(RECONCILE)

    def begin_reconcile(self) -> None:
        self.reconcile_pending = False
        self.last_queued_seq = self.last_sent_seq


class DeliveryHub:
    """Fan out persisted delivery events to WebSocket subscribers."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._lock = threading.RLock()
        self._subscriptions: set[DeliverySubscription] = set()
        self._listener = DeliveryNotificationListener(
            self._handle_notification,
            self._reconcile,
        )

    def subscribe(
        self, match_id: str, since: int, loop: asyncio.AbstractEventLoop
    ) -> DeliverySubscription:
        subscription = DeliverySubscription(
            match_id=match_id,
            loop=loop,
            last_queued_seq=since,
        )
        subscription.last_sent_seq = since
        with self._lock:
            self._subscriptions.add(subscription)
            self._listener.start()
        return subscription

    def unsubscribe(self, subscription: DeliverySubscription) -> None:
        subscription.closed = True
        with self._lock:
            self._subscriptions.discard(subscription)
            if not self._subscriptions:
                self._listener.stop()

    def match_exists(self, match_id: str) -> bool:
        with sessionmaker(bind=self.engine)() as session:
            return session.scalar(
                select(Match.id).where(Match.id == match_id)
            ) is not None

    def load_balls(self, match_id: str, since: int) -> list[dict[str, object]]:
        """Load one bounded history page for compatibility with callers."""
        return self.load_ball_page(match_id, since, HISTORY_PAGE_SIZE)

    def load_ball_page(
        self, match_id: str, since: int, limit: int = HISTORY_PAGE_SIZE
    ) -> list[dict[str, object]]:
        with sessionmaker(bind=self.engine)() as session:
            balls = session.scalars(
                select(Ball)
                .where(Ball.match_id == match_id, Ball.seq > since)
                .order_by(Ball.seq)
                .limit(limit)
            ).all()
            return [ball_event(ball) for ball in balls]

    def _handle_notification(self, payload: dict[str, object]) -> None:
        match_id = payload.get("match_id")
        sequence = payload.get("seq")
        if not isinstance(match_id, str) or not isinstance(sequence, int):
            return
        with sessionmaker(bind=self.engine)() as session:
            ball = session.scalar(
                select(Ball).where(
                    Ball.match_id == match_id,
                    Ball.seq == sequence,
                )
            )
            if ball is None:
                return
            self.publish(ball_event(ball))

    def _reconcile(self) -> None:
        with self._lock:
            subscriptions = tuple(self._subscriptions)
        for subscription in subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.request_reconcile
            )

    def publish(self, event: dict[str, object]) -> None:
        with self._lock:
            subscriptions = tuple(self._subscriptions)
        for subscription in subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue, event
            )


_default_hub: DeliveryHub | None = None


def get_realtime_hub() -> DeliveryHub:
    global _default_hub
    if _default_hub is None:
        from app.db.session import engine

        _default_hub = DeliveryHub(engine)
    return _default_hub
