from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Ball, Innings, Match, Prediction, User
from app.services.match_format import INNINGS_OVERS


PREDICTION_BUCKETS = ("0-5", "6-10", "11+")


class PredictionServiceError(ValueError):
    """Base error for prediction submission and settlement failures."""


class PredictionMatchNotFoundError(PredictionServiceError):
    pass


class PredictionInningsNotFoundError(PredictionServiceError):
    pass


class PredictionInningsInactiveError(PredictionServiceError):
    pass


class PredictionOverStartedError(PredictionServiceError):
    pass


class DuplicatePredictionError(PredictionServiceError):
    pass


def create_prediction(
    session: Session,
    *,
    user: User,
    match_id: str,
    innings_number: int,
    over_number: int,
    bucket: str,
) -> Prediction:
    """Create a fan prediction under the match-row transaction lock."""
    if bucket not in PREDICTION_BUCKETS:
        raise PredictionServiceError("invalid prediction bucket")
    if over_number < 0 or over_number >= INNINGS_OVERS:
        raise PredictionServiceError("over is outside the match format")

    match = session.scalar(
        select(Match).where(Match.id == match_id).with_for_update()
    )
    if match is None:
        raise PredictionMatchNotFoundError(f"match {match_id!r} does not exist")
    if match.status == "completed":
        raise PredictionInningsInactiveError("match is completed")

    innings = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id,
            Innings.innings_number == innings_number,
        )
    )
    if innings is None:
        raise PredictionInningsNotFoundError(
            f"innings {innings_number!r} does not exist for match {match_id!r}"
        )
    if innings.status != "live":
        raise PredictionInningsInactiveError("innings is not active")

    over_started = session.scalar(
        select(Ball.id).where(
            Ball.match_id == match.id,
            Ball.innings_id == innings.id,
            Ball.over_number == over_number,
        )
    )
    if over_started is not None:
        raise PredictionOverStartedError("prediction over has already started")

    duplicate = session.scalar(
        select(Prediction.id).where(
            Prediction.user_id == user.id,
            Prediction.match_id == match.id,
            Prediction.innings_number == innings.innings_number,
            Prediction.over_number == over_number,
        )
    )
    if duplicate is not None:
        raise DuplicatePredictionError("prediction already exists")

    prediction = Prediction(
        user_id=user.id,
        match_id=match.id,
        innings_number=innings.innings_number,
        over_number=over_number,
        bucket=bucket,
        points=0,
    )
    session.add(prediction)
    session.flush()
    return prediction


def settle_over_predictions(
    session: Session,
    *,
    match_id: str,
    innings_number: int,
    over_number: int,
    force: bool = False,
) -> int:
    """Settle one over from persisted balls, at most once per prediction.

    The match-row lock serializes settlement with delivery insertion and with
    other settlement callers. ``record_delivery`` already holds this lock;
    PostgreSQL permits the same transaction to acquire it again, so keeping
    the lock here makes this service safe when called directly as well.
    The caller remains responsible for committing or rolling back.
    """
    match = session.scalar(
        select(Match).where(Match.id == match_id).with_for_update()
    )
    if match is None:
        return 0

    innings = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id,
            Innings.innings_number == innings_number,
        )
    )
    if innings is None:
        return 0

    legal_balls = session.scalar(
        select(func.count(Ball.id)).where(
            Ball.match_id == match_id,
            Ball.innings_id == innings.id,
            Ball.over_number == over_number,
            Ball.is_legal.is_(True),
        )
    ) or 0
    if not force and legal_balls < 6:
        return 0

    actual_runs = session.scalar(
        select(func.coalesce(func.sum(Ball.total_runs), 0)).where(
            Ball.match_id == match_id,
            Ball.innings_id == innings.id,
            Ball.over_number == over_number,
        )
    ) or 0
    actual_bucket = classify_bucket(int(actual_runs))
    predictions = session.scalars(
        select(Prediction)
        .where(
            Prediction.match_id == match_id,
            Prediction.innings_number == innings_number,
            Prediction.over_number == over_number,
            Prediction.scored_at.is_(None),
        )
        .with_for_update()
    ).all()
    now = datetime.now(timezone.utc)
    for prediction in predictions:
        prediction.points = score_prediction(prediction.bucket, actual_bucket)
        prediction.scored_at = now
    return len(predictions)


def classify_bucket(runs: int) -> str:
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    return "11+"


def score_prediction(predicted_bucket: str, actual_bucket: str) -> int:
    if predicted_bucket == actual_bucket:
        return 10
    bucket_index = {bucket: index for index, bucket in enumerate(PREDICTION_BUCKETS)}
    if abs(bucket_index[predicted_bucket] - bucket_index[actual_bucket]) == 1:
        return 3
    return 0
