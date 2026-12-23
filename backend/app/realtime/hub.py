from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.db.models import Ball, BallCommentary, ChatMessage, Match
from app.realtime.events import (
    CHAT_NOTIFICATION_CHANNEL,
    COMMENTARY_NOTIFICATION_CHANNEL,
    ball_event,
    chat_event,
    commentary_event,
)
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
    chat_queue: asyncio.Queue[object] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE)
    )
    last_chat_id: int = 0
    last_queued_chat_id: int = 0
    commentary_queue: asyncio.Queue[object] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE)
    )
    last_commentary_publish_seq: int = 0
    last_queued_commentary_publish_seq: int = 0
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

    def enqueue_chat(self, event: dict[str, object]) -> None:
        if self.closed or self.reconcile_pending or event["match_id"] != self.match_id:
            return
        message_id = int(event["message_id"])
        if message_id <= self.last_queued_chat_id:
            return
        if self.chat_queue.full():
            self.closed = True
            while not self.chat_queue.empty():
                self.chat_queue.get_nowait()
            self.chat_queue.put_nowait(QUEUE_OVERFLOW)
            return
        self.last_queued_chat_id = message_id
        self.chat_queue.put_nowait(event)

    def enqueue_commentary(self, event: dict[str, object]) -> None:
        if self.closed or self.reconcile_pending or event["match_id"] != self.match_id:
            return
        raw_publish_seq = event.get("publish_seq")
        if raw_publish_seq is None:
            return
        publish_seq = int(raw_publish_seq)
        if publish_seq <= self.last_queued_commentary_publish_seq:
            return
        if self.commentary_queue.full():
            self.closed = True
            while not self.commentary_queue.empty():
                self.commentary_queue.get_nowait()
            self.commentary_queue.put_nowait(QUEUE_OVERFLOW)
            return
        self.last_queued_commentary_publish_seq = publish_seq
        self.commentary_queue.put_nowait(event)

    def mark_sent(self, sequence: int) -> None:
        self.last_sent_seq = max(self.last_sent_seq, sequence)
        self.last_queued_seq = max(self.last_queued_seq, sequence)

    def mark_chat_sent(self, message_id: int) -> None:
        self.last_chat_id = max(self.last_chat_id, message_id)
        self.last_queued_chat_id = max(self.last_queued_chat_id, message_id)

    def mark_commentary_sent(self, publish_seq: int) -> None:
        self.last_commentary_publish_seq = max(
            self.last_commentary_publish_seq, publish_seq
        )
        self.last_queued_commentary_publish_seq = max(
            self.last_queued_commentary_publish_seq, publish_seq
        )

    def request_reconcile(self) -> None:
        if self.closed:
            return
        self.reconcile_pending = True
        self.last_queued_seq = self.last_sent_seq
        while not self.queue.empty():
            self.queue.get_nowait()
        while not self.chat_queue.empty():
            self.chat_queue.get_nowait()
        while not self.commentary_queue.empty():
            self.commentary_queue.get_nowait()
        self.queue.put_nowait(RECONCILE)

    def begin_reconcile(self) -> None:
        self.reconcile_pending = False
        self.last_queued_seq = self.last_sent_seq
        self.last_queued_chat_id = self.last_chat_id
        self.last_queued_commentary_publish_seq = self.last_commentary_publish_seq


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
        channel = payload.get("_channel")
        if channel == CHAT_NOTIFICATION_CHANNEL:
            self._handle_chat_notification(payload)
            return
        if channel == COMMENTARY_NOTIFICATION_CHANNEL:
            self._handle_commentary_notification(payload)
            return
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

    def _handle_chat_notification(self, payload: dict[str, object]) -> None:
        match_id = payload.get("match_id")
        message_id = payload.get("message_id")
        if not isinstance(match_id, str) or not isinstance(message_id, int):
            return
        with sessionmaker(bind=self.engine)() as session:
            message = session.scalar(
                select(ChatMessage)
                .options(joinedload(ChatMessage.user))
                .where(
                    ChatMessage.match_id == match_id,
                    ChatMessage.id == message_id,
                )
            )
            if message is None:
                return
            self.publish_chat(chat_event(message))

    def _handle_commentary_notification(self, payload: dict[str, object]) -> None:
        match_id = payload.get("match_id")
        commentary_id = payload.get("commentary_id")
        if not isinstance(match_id, str) or not isinstance(commentary_id, int):
            return
        with sessionmaker(bind=self.engine)() as session:
            commentary = session.scalar(
                select(BallCommentary)
                .options(joinedload(BallCommentary.ball))
                .where(
                    BallCommentary.match_id == match_id,
                    BallCommentary.id == commentary_id,
                    BallCommentary.status == "completed",
                    BallCommentary.publish_seq.is_not(None),
                )
            )
            if commentary is None:
                return
            self.publish_commentary(commentary_event(commentary))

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

    def publish_chat(self, event: dict[str, object]) -> None:
        with self._lock:
            subscriptions = tuple(self._subscriptions)
        for subscription in subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue_chat, event
            )

    def publish_commentary(self, event: dict[str, object]) -> None:
        with self._lock:
            subscriptions = tuple(self._subscriptions)
        for subscription in subscriptions:
            subscription.loop.call_soon_threadsafe(
                subscription.enqueue_commentary, event
            )

    def load_commentary_page(
        self, match_id: str, after_publish_seq: int, limit: int = HISTORY_PAGE_SIZE
    ) -> list[dict[str, object]]:
        with sessionmaker(bind=self.engine)() as session:
            rows = session.scalars(
                select(BallCommentary)
                .options(joinedload(BallCommentary.ball))
                .where(
                    BallCommentary.match_id == match_id,
                    BallCommentary.status == "completed",
                    BallCommentary.publish_seq.is_not(None),
                    BallCommentary.publish_seq > after_publish_seq,
                )
                .order_by(BallCommentary.publish_seq.asc())
                .limit(limit)
            ).all()
            return [commentary_event(row) for row in rows]

    def load_recent_commentary(
        self, match_id: str, limit: int = 50
    ) -> list[dict[str, object]]:
        with sessionmaker(bind=self.engine)() as session:
            rows = session.scalars(
                select(BallCommentary)
                .options(joinedload(BallCommentary.ball))
                .where(
                    BallCommentary.match_id == match_id,
                    BallCommentary.status == "completed",
                    BallCommentary.publish_seq.is_not(None),
                )
                .order_by(BallCommentary.publish_seq.desc())
                .limit(limit)
            ).all()
            return [commentary_event(row) for row in reversed(rows)]

    def load_chat_page(
        self, match_id: str, after_id: int, limit: int = HISTORY_PAGE_SIZE
    ) -> list[dict[str, object]]:
        with sessionmaker(bind=self.engine)() as session:
            messages = session.scalars(
                select(ChatMessage)
                .options(joinedload(ChatMessage.user))
                .where(
                    ChatMessage.match_id == match_id,
                    ChatMessage.id > after_id,
                    ChatMessage.moderation_status == "approved",
                )
                .order_by(ChatMessage.id)
                .limit(limit)
            ).all()
            return [chat_event(message) for message in messages]

    def load_recent_chat(
        self, match_id: str, limit: int = 50
    ) -> list[dict[str, object]]:
        with sessionmaker(bind=self.engine)() as session:
            messages = session.scalars(
                select(ChatMessage)
                .options(joinedload(ChatMessage.user))
                .where(
                    ChatMessage.match_id == match_id,
                    ChatMessage.moderation_status == "approved",
                )
                .order_by(ChatMessage.id.desc())
                .limit(limit)
            ).all()
            return [chat_event(message) for message in reversed(messages)]


_default_hub: DeliveryHub | None = None


def get_realtime_hub() -> DeliveryHub:
    global _default_hub
    if _default_hub is None:
        from app.db.session import engine

        _default_hub = DeliveryHub(engine)
    return _default_hub
