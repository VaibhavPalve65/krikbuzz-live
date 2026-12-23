from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_db, require_fan
from app.db.models import ChatMessage, User
from app.services.chat_service import (
    ChatMatchNotFoundError,
    ChatModerationRejectedError,
    ChatModerationUnavailableError,
    ChatRateLimitError,
    ChatServiceError,
    ChatTextInvalidError,
    create_chat_message,
    recent_chat_messages,
)


router = APIRouter(prefix="/matches")


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ChatResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    match_id: str
    display_name: str
    text: str
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    messages: list[ChatResponse]


def _response(message: ChatMessage) -> ChatResponse:
    return ChatResponse(
        id=message.id,
        match_id=message.match_id,
        display_name=message.user.name,
        text=message.text,
        created_at=message.created_at,
    )


@router.post(
    "/{match_id}/chat",
    response_model=ChatResponse,
    status_code=status.HTTP_201_CREATED,
)
def send_chat(
    match_id: str,
    payload: ChatRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(require_fan),
) -> ChatResponse:
    try:
        message = create_chat_message(
            session,
            user=current_user,
            match_id=match_id,
            message_text=payload.text,
        )
        session.commit()
        session.refresh(message)
        return _response(message)
    except ChatMatchNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ChatRateLimitError as error:
        session.rollback()
        raise HTTPException(status_code=429, detail=str(error)) from error
    except ChatModerationRejectedError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ChatModerationUnavailableError as error:
        session.rollback()
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ChatTextInvalidError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ChatServiceError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get(
    "/{match_id}/chat",
    response_model=ChatHistoryResponse,
)
def get_chat_history(
    match_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_db),
) -> ChatHistoryResponse:
    try:
        messages = recent_chat_messages(session, match_id=match_id, limit=limit)
    except ChatMatchNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return ChatHistoryResponse(messages=[_response(message) for message in messages])
