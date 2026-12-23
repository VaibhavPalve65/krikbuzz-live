from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, joinedload

from app.db.models import ChatMessage, Match, User
from app.realtime.events import publish_chat_notification
from app.services import moderation


MAX_CHAT_LENGTH = 4000
RATE_LIMIT_COUNT = 5
RATE_LIMIT_WINDOW_SECONDS = 10


class ChatServiceError(ValueError):
    pass


class ChatMatchNotFoundError(ChatServiceError):
    pass


class ChatTextInvalidError(ChatServiceError):
    pass


class ChatRateLimitError(ChatServiceError):
    pass


class ChatModerationRejectedError(ChatServiceError):
    pass


class ChatModerationUnavailableError(ChatServiceError):
    pass


def _lock_user_rate_window(session: Session, user_id: object) -> None:
    """Serialize a user's rate-limit check across all application processes."""
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtextextended(CAST(:lock_key AS text), 0))"
        ),
        {"lock_key": f"krikbuzz-chat-rate:{user_id}"},
    )


def create_chat_message(
    session: Session,
    *,
    user: User,
    match_id: str,
    message_text: str,
) -> ChatMessage:
    text_value = message_text.strip()

    if not text_value or len(text_value) > MAX_CHAT_LENGTH:
        raise ChatTextInvalidError(
            "chat text must be between 1 and 4000 characters"
        )

    # 1. Verify the match exists.
    match_exists = session.scalar(
        select(Match.id).where(Match.id == match_id)
    )

    if match_exists is None:
        raise ChatMatchNotFoundError(
            f"match {match_id!r} does not exist"
        )

    # 2. Serialize requests for this user across PostgreSQL processes.
    _lock_user_rate_window(session, user.id)

    # 3. Check the rolling 10-second rate limit.
    recent_count_statement = (
        select(func.count(ChatMessage.id))
        .where(
            ChatMessage.user_id == user.id,
            ChatMessage.moderation_status == "approved",
            ChatMessage.created_at
            >= func.clock_timestamp()
            - text(":rate_window * INTERVAL '1 second'"),
        )
        .params(rate_window=RATE_LIMIT_WINDOW_SECONDS)
    )

    recent_count = session.scalar(recent_count_statement) or 0

    if int(recent_count) >= RATE_LIMIT_COUNT:
        raise ChatRateLimitError("chat rate limit exceeded")

    # 4. Only eligible messages reach Gemini.
    try:
        decision = moderation.moderate_text(text_value)
    except moderation.ModerationUnavailableError as error:
        raise ChatModerationUnavailableError(str(error)) from error

    if not decision.allowed:
        raise ChatModerationRejectedError(
            decision.reason or "message rejected"
        )

    # 5. Persist the approved message.
    message = ChatMessage(
        user_id=user.id,
        match_id=match_id,
        text=text_value,
        moderation_status="approved",
        created_at=func.clock_timestamp(),
    )

    session.add(message)
    session.flush()
    session.refresh(message)

    # 6. Notification is delivered only after caller commits.
    publish_chat_notification(session, message)

    return message


def recent_chat_messages(
    session: Session, *, match_id: str, limit: int = 50
) -> list[ChatMessage]:
    if session.scalar(select(Match.id).where(Match.id == match_id)) is None:
        raise ChatMatchNotFoundError(f"match {match_id!r} does not exist")
    bounded_limit = max(1, min(limit, 100))
    messages = session.scalars(
        select(ChatMessage)
        .options(joinedload(ChatMessage.user))
        .where(
            ChatMessage.match_id == match_id,
            ChatMessage.moderation_status == "approved",
        )
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        .limit(bounded_limit)
    ).all()
    return list(reversed(messages))
