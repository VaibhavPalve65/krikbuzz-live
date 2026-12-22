from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_db, require_admin
from app.db.models import Ball, Innings, Match
from app.services.delivery_service import reconstruct_innings_score
from app.services.delivery_service import CompletedMatchError
from app.services.simulator import (
    DEMO_MATCH_ID,
    CricketSimulator,
    SimulatorConfigurationError,
    SimulatorLockUnavailable,
)
from app.db.models import User
from sqlalchemy.exc import SQLAlchemyError


router = APIRouter(prefix="/matches")


class InningsSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    innings_number: int
    batting_team: str
    bowling_team: str
    status: str


class MatchSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    status: str
    innings: list[InningsSummary]


class MatchesResponse(BaseModel):
    matches: list[MatchSummary]


class BallResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    match_id: str
    innings_id: int
    batter_id: int
    bowler_id: int
    dismissed_player_id: int | None
    seq: int
    over_number: int
    delivery_number: int
    batter_runs: int
    extra_runs: int
    extra_type: str | None
    total_runs: int
    is_legal: bool
    wicket_type: str | None
    created_at: datetime


class BallsResponse(BaseModel):
    balls: list[BallResponse]


class ScorecardInnings(BaseModel):
    id: int
    innings_number: int
    batting_team: str
    bowling_team: str
    status: str
    score: int
    wickets: int
    legal_balls: int
    overs: str
    run_rate: float


class ScorecardResponse(BaseModel):
    match_id: str
    name: str
    status: str
    innings: list[ScorecardInnings]


def _get_match(session: Session, match_id: str) -> Match:
    match = session.scalar(
        select(Match)
        .where(Match.id == match_id)
        .options(selectinload(Match.innings))
    )
    if match is None:
        raise HTTPException(status_code=404, detail="match not found")
    return match


@router.get("", response_model=MatchesResponse)
def list_matches(session: Session = Depends(get_db)) -> MatchesResponse:
    matches = session.scalars(
        select(Match)
        .options(selectinload(Match.innings))
        .order_by(Match.created_at, Match.id)
    ).all()
    return MatchesResponse(matches=matches)


@router.get("/{match_id}/balls", response_model=BallsResponse)
def list_balls(
    match_id: str,
    since: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> BallsResponse:
    _get_match(session, match_id)
    balls = session.scalars(
        select(Ball)
        .where(Ball.match_id == match_id, Ball.seq > since)
        .order_by(Ball.seq)
    ).all()
    return BallsResponse(balls=balls)


@router.get("/{match_id}/scorecard", response_model=ScorecardResponse)
def get_scorecard(
    match_id: str, session: Session = Depends(get_db)
) -> ScorecardResponse:
    match = _get_match(session, match_id)
    innings = sorted(match.innings, key=lambda item: item.innings_number)
    scorecards = []
    for current_innings in innings:
        score = reconstruct_innings_score(
            session,
            match_id=match.id,
            innings_id=current_innings.id,
        )
        scorecards.append(
            ScorecardInnings(
                id=current_innings.id,
                innings_number=current_innings.innings_number,
                batting_team=current_innings.batting_team,
                bowling_team=current_innings.bowling_team,
                status=current_innings.status,
                score=score.total_runs,
                wickets=score.wickets,
                legal_balls=score.legal_balls,
                overs=score.overs,
                run_rate=score.run_rate,
            )
        )
    return ScorecardResponse(
        match_id=match.id,
        name=match.name,
        status=match.status,
        innings=scorecards,
    )


@router.post("/{match_id}/simulate")
def simulate_match(
    match_id: str,
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict[str, str]:
    if match_id != DEMO_MATCH_ID:
        raise HTTPException(status_code=404, detail="match not found")
    if session.scalar(select(Match.id).where(Match.id == match_id)) is None:
        raise HTTPException(status_code=404, detail="match not found")
    try:
        executed = CricketSimulator(session.get_bind()).run_once()
    except CompletedMatchError as error:
        raise HTTPException(status_code=409, detail="match already completed") from error
    except (SQLAlchemyError, SimulatorConfigurationError) as error:
        raise HTTPException(status_code=503, detail="simulation unavailable") from error
    if not executed:
        raise HTTPException(status_code=409, detail="simulation already running")
    return {"status": "simulated", "match_id": match_id}
