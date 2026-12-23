from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.models import Ball, ChatMessage


DELIVERY_NOTIFICATION_CHANNEL = "krikbuzz_ball_events"
CHAT_NOTIFICATION_CHANNEL = "krikbuzz_chat_events"


def ball_event(ball: Ball) -> dict[str, object]:
    """Serialize a persisted ball for HTTP and WebSocket delivery."""
    return {
        "type": "ball",
        "id": ball.id,
        "match_id": ball.match_id,
        "innings_id": ball.innings_id,
        "batter_id": ball.batter_id,
        "bowler_id": ball.bowler_id,
        "dismissed_player_id": ball.dismissed_player_id,
        "seq": ball.seq,
        "over_number": ball.over_number,
        "delivery_number": ball.delivery_number,
        "batter_runs": ball.batter_runs,
        "extra_runs": ball.extra_runs,
        "extra_type": ball.extra_type,
        "total_runs": ball.total_runs,
        "is_legal": ball.is_legal,
        "wicket_type": ball.wicket_type,
        "created_at": ball.created_at.isoformat(),
    }


def publish_ball_notification(session: Session, ball: Ball) -> None:
    """Queue a transactional PostgreSQL notification for a persisted ball.

    PostgreSQL delivers NOTIFY payloads only after the surrounding transaction
    commits. A rollback therefore cannot broadcast an uncommitted delivery.
    """
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    payload = json.dumps(
        {"match_id": ball.match_id, "seq": ball.seq},
        separators=(",", ":"),
    )
    session.execute(
        text(
            "SELECT pg_notify(:channel, :payload)"
        ),
        {
            "channel": DELIVERY_NOTIFICATION_CHANNEL,
            "payload": payload,
        },
    )


def chat_event(message: ChatMessage) -> dict[str, object]:
    """Serialize a persisted chat message for HTTP and WebSocket delivery."""
    return {
        "type": "chat",
        "id": message.id,
        "message_id": message.id,
        "match_id": message.match_id,
        "display_name": message.user.name,
        "text": message.text,
        "created_at": message.created_at.isoformat(),
    }


def publish_chat_notification(session: Session, message: ChatMessage) -> None:
    """Queue a transactional notification for a persisted chat message."""
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    payload = json.dumps(
        {"message_id": message.id, "match_id": message.match_id},
        separators=(",", ":"),
    )
    session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": CHAT_NOTIFICATION_CHANNEL, "payload": payload},
    )
