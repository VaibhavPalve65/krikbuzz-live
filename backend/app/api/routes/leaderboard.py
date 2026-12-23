from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.db.models import Match, Prediction, User


router = APIRouter()


class LeaderboardEntry(BaseModel):
    rank: int
    name: str
    total_points: int
    correct_predictions: int
    total_settled_predictions: int


def _leaderboard_rows(
    session: Session, match_id: str | None = None
) -> list[LeaderboardEntry]:
    filters = [Prediction.scored_at.is_not(None)]
    if match_id is not None:
        filters.append(Prediction.match_id == match_id)
    rows = session.execute(
        select(
            User.name,
            func.coalesce(func.sum(Prediction.points), 0).label("total_points"),
            func.count().filter(Prediction.points == 10).label(
                "correct_predictions"
            ),
            func.count(Prediction.id).label("total_settled_predictions"),
        )
        .join(Prediction, Prediction.user_id == User.id)
        .where(*filters)
        .group_by(User.id, User.name)
        .order_by(
            func.coalesce(func.sum(Prediction.points), 0).desc(),
            func.count().filter(Prediction.points == 10).desc(),
            User.name.asc(),
        )
    ).all()
    return [
        LeaderboardEntry(
            rank=index,
            name=row.name,
            total_points=int(row.total_points or 0),
            correct_predictions=int(row.correct_predictions or 0),
            total_settled_predictions=int(row.total_settled_predictions or 0),
        )
        for index, row in enumerate(rows, start=1)
    ]


@router.get("/api/leaderboard", response_model=list[LeaderboardEntry])
def get_leaderboard(session: Session = Depends(get_db)) -> list[LeaderboardEntry]:
    return _leaderboard_rows(session)


@router.get(
    "/api/matches/{match_id}/leaderboard",
    response_model=list[LeaderboardEntry],
)
def get_match_leaderboard(
    match_id: str, session: Session = Depends(get_db)
) -> list[LeaderboardEntry]:
    if session.scalar(select(Match.id).where(Match.id == match_id)) is None:
        raise HTTPException(status_code=404, detail="match not found")
    return _leaderboard_rows(session, match_id)
