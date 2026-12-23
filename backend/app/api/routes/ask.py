from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, get_db
from app.db.models import User
from app.services import ask_service
from app.services.ask_service import (
    AskMatchError,
    AskMatchNotFoundError,
    AskProviderUnavailableError,
    AskQuestionInvalidError,
    AskRateLimitError,
    MAX_QUESTION_LENGTH,
)


router = APIRouter(prefix="/matches")


class Citation(BaseModel):
    kind: str
    ref: str


class AskMatchRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)


class AskMatchResponse(BaseModel):
    match_id: str
    question: str
    answer: str
    grounded: bool
    snapshot_seq: int
    citations: list[Citation]
    model: str
    answered_at: datetime


@router.post("/{match_id}/ask", response_model=AskMatchResponse)
def ask_match(
    match_id: str,
    payload: AskMatchRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AskMatchResponse:
    try:
        record = ask_service.answer_match_question(
            session,
            user=current_user,
            match_id=match_id,
            question_text=payload.question,
        )
        session.commit()
        session.refresh(record)
        return AskMatchResponse(
            match_id=record.match_id,
            question=record.question,
            answer=record.answer,
            grounded=record.grounded,
            snapshot_seq=record.snapshot_seq,
            citations=[Citation(**item) for item in record.citations],
            model=record.model,
            answered_at=record.created_at,
        )
    except AskMatchNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except AskRateLimitError as error:
        session.rollback()
        raise HTTPException(status_code=429, detail=str(error)) from error
    except AskProviderUnavailableError as error:
        session.rollback()
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AskQuestionInvalidError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except AskMatchError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
