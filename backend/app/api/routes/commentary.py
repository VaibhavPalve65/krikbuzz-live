from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.db.models import BallCommentary, Match
from app.services.commentary_service import (
    get_ball_commentary,
    list_completed_commentary,
)


router = APIRouter(prefix="/matches")


class CommentaryItemResponse(BaseModel):
    id: int
    match_id: str
    ball_id: int
    seq: int
    innings_id: int
    over_number: int
    delivery_number: int
    status: str
    text: str | None
    model: str | None
    publish_seq: int | None
    completed_at: datetime | None


class CommentaryListResponse(BaseModel):
    commentary: list[CommentaryItemResponse]


def _serialize(item: BallCommentary) -> CommentaryItemResponse:
    ball = item.ball
    return CommentaryItemResponse(
        id=item.id,
        match_id=item.match_id,
        ball_id=item.ball_id,
        seq=item.seq,
        innings_id=ball.innings_id,
        over_number=ball.over_number,
        delivery_number=ball.delivery_number,
        status=item.status,
        text=item.text,
        model=item.model,
        publish_seq=item.publish_seq,
        completed_at=item.completed_at,
    )


def _require_match(session: Session, match_id: str) -> None:
    if session.scalar(select(Match.id).where(Match.id == match_id)) is None:
        raise HTTPException(status_code=404, detail="match not found")


@router.get("/{match_id}/commentary", response_model=CommentaryListResponse)
def list_commentary(
    match_id: str,
    since: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db),
) -> CommentaryListResponse:
    _require_match(session, match_id)
    rows = list_completed_commentary(
        session, match_id=match_id, since=since, limit=limit
    )
    return CommentaryListResponse(commentary=[_serialize(row) for row in rows])


@router.get(
    "/{match_id}/commentary/{seq}",
    response_model=CommentaryItemResponse,
)
def get_commentary_for_ball(
    match_id: str,
    seq: int,
    session: Session = Depends(get_db),
) -> CommentaryItemResponse:
    _require_match(session, match_id)
    row = get_ball_commentary(session, match_id=match_id, seq=seq)
    if row is None:
        raise HTTPException(status_code=404, detail="commentary not found")
    return _serialize(row)
