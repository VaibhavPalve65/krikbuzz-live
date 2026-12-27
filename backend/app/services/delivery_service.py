from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Ball, Innings, Match, Player
from app.domain.cricket.scoring import Delivery, InningsScore, validate_delivery
from app.realtime.events import publish_ball_notification
from app.services.commentary_service import enqueue_ball_commentary
from app.services.match_format import (
    DEMO_MATCH_ID,
    INNINGS_OVERS,
    MAX_LEGAL_BALLS,
    MAX_WICKETS,
)
from app.services.prediction_service import settle_over_predictions


class DeliveryServiceError(ValueError):
    """Base error for invalid delivery persistence requests."""


class MatchNotFoundError(DeliveryServiceError):
    pass


class InningsNotFoundError(DeliveryServiceError):
    pass


class PlayerNotFoundError(DeliveryServiceError):
    pass


class TeamMembershipError(DeliveryServiceError):
    pass


class WicketConsistencyError(DeliveryServiceError):
    pass


class DuplicateDismissalError(DeliveryServiceError):
    pass


class CompletedInningsError(DeliveryServiceError):
    pass


class CompletedMatchError(DeliveryServiceError):
    pass


def record_delivery(
    session: Session,
    *,
    match_id: str,
    innings_id: int,
    batter_id: int,
    bowler_id: int,
    delivery: Delivery,
    dismissed_player_id: int | None = None,
) -> Ball:
    """Validate and flush one persisted delivery.

    The caller owns the transaction and must commit or roll it back. The match
    row is locked before sequence and legal-ball allocation so concurrent
    writers for the same match serialize on PostgreSQL.
    """
    validate_delivery(delivery)

    match = session.scalar(
        select(Match).where(Match.id == match_id).with_for_update()
    )
    if match is None:
        raise MatchNotFoundError(f"match {match_id!r} does not exist")
    if match.status == "completed":
        raise CompletedMatchError(f"match {match_id!r} is completed")

    innings = session.scalar(
        select(Innings).where(
            Innings.id == innings_id,
            Innings.match_id == match.id,
        )
    )
    if innings is None:
        raise InningsNotFoundError(
            f"innings {innings_id!r} does not belong to match {match_id!r}"
        )
    if innings.status == "completed":
        raise CompletedInningsError(f"innings {innings_id!r} is completed")

    batter = _get_player(session, batter_id, match_id, "batter")
    bowler = _get_player(session, bowler_id, match_id, "bowler")
    _require_team(batter, innings.batting_team, "batter", innings_id)
    _require_team(bowler, innings.bowling_team, "bowler", innings_id)

    if delivery.wicket != (dismissed_player_id is not None):
        raise WicketConsistencyError(
            "wicket and dismissed_player_id must agree"
        )

    dismissed_player = None
    if dismissed_player_id is not None:
        dismissed_player = _get_player(
            session, dismissed_player_id, match_id, "dismissed player"
        )
        _require_team(
            dismissed_player,
            innings.batting_team,
            "dismissed player",
            innings_id,
        )
        already_dismissed = session.scalar(
            select(Ball.id).where(
                Ball.match_id == match.id,
                Ball.innings_id == innings.id,
                Ball.dismissed_player_id == dismissed_player.id,
            )
        )
        if already_dismissed is not None:
            raise DuplicateDismissalError(
                f"player {dismissed_player.id!r} was already dismissed"
            )

    next_seq = session.scalar(
        select(func.coalesce(func.max(Ball.seq), 0) + 1).where(
            Ball.match_id == match.id
        )
    )
    legal_balls = session.scalar(
        select(func.count(Ball.id)).where(
            Ball.match_id == match.id,
            Ball.innings_id == innings.id,
            Ball.is_legal.is_(True),
        )
    )
    next_seq = int(next_seq or 1)
    legal_balls = int(legal_balls or 0)

    ball = Ball(
        match_id=match.id,
        innings_id=innings.id,
        batter_id=batter.id,
        bowler_id=bowler.id,
        dismissed_player_id=(dismissed_player.id if dismissed_player else None),
        seq=next_seq,
        over_number=legal_balls // 6,
        delivery_number=(legal_balls % 6) + 1,
        batter_runs=delivery.batter_runs,
        extra_runs=delivery.extra_runs,
        extra_type=delivery.extra_type,
        total_runs=delivery.total_runs,
        is_legal=delivery.is_legal,
        wicket_type=delivery.wicket_type,
    )
    session.add(ball)
    session.flush()
    enqueue_ball_commentary(session, ball)
    publish_ball_notification(session, ball)
    _advance_match_lifecycle(session, match, innings)
    settle_over_predictions(
        session,
        match_id=match.id,
        innings_number=innings.innings_number,
        over_number=ball.over_number,
        force=innings.status == "completed",
    )
    return ball


def _is_chase_innings(match_id: str, innings_number: int) -> bool:
    if match_id == DEMO_MATCH_ID:
        return innings_number % 2 == 0
    return innings_number == 2


def _advance_match_lifecycle(
    session: Session, match: Match, innings: Innings
) -> None:
    score = reconstruct_innings_score(
        session, match_id=match.id, innings_id=innings.id
    )
    target_reached = False
    if _is_chase_innings(match.id, innings.innings_number):
        previous_innings = session.scalar(
            select(Innings).where(
                Innings.match_id == match.id,
                Innings.innings_number == innings.innings_number - 1,
            )
        )
        if previous_innings is not None:
            previous_score = reconstruct_innings_score(
                session,
                match_id=match.id,
                innings_id=previous_innings.id,
            )
            target_reached = score.total_runs >= previous_score.total_runs + 1

    innings_complete = (
        score.wickets >= MAX_WICKETS
        or score.legal_balls >= MAX_LEGAL_BALLS
        or target_reached
    )
    if not innings_complete:
        return

    innings.status = "completed"
    if match.id != DEMO_MATCH_ID and innings.innings_number == 2:
        match.status = "completed"
        session.flush()
        return

    if match.id == DEMO_MATCH_ID:
        match.status = "live"

    next_innings_number = innings.innings_number + 1
    next_innings = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id,
            Innings.innings_number == next_innings_number,
        )
    )
    if next_innings is None:
        session.add(
            Innings(
                match_id=match.id,
                innings_number=next_innings_number,
                batting_team=innings.bowling_team,
                bowling_team=innings.batting_team,
                status="live",
            )
        )
    session.flush()


def reconstruct_innings_score(
    session: Session, *, match_id: str, innings_id: int
) -> InningsScore:
    """Rebuild an :class:`InningsScore` from persisted balls."""
    innings = session.scalar(
        select(Innings).where(
            Innings.id == innings_id,
            Innings.match_id == match_id,
        )
    )
    if innings is None:
        raise InningsNotFoundError(
            f"innings {innings_id!r} does not belong to match {match_id!r}"
        )

    balls = session.scalars(
        select(Ball)
        .where(Ball.match_id == match_id, Ball.innings_id == innings.id)
        .order_by(Ball.seq)
    )
    score = InningsScore()
    for ball in balls:
        score.add_delivery(
            Delivery(
                batter_runs=ball.batter_runs,
                extra_runs=ball.extra_runs,
                extra_type=ball.extra_type,
                wicket=ball.wicket_type is not None,
                wicket_type=ball.wicket_type,
            )
        )
    return score


def _get_player(
    session: Session, player_id: int, match_id: str, label: str
) -> Player:
    player = session.scalar(
        select(Player).where(
            Player.id == player_id,
            Player.match_id == match_id,
        )
    )
    if player is None:
        raise PlayerNotFoundError(
            f"{label} {player_id!r} does not belong to match {match_id!r}"
        )
    return player


def _require_team(
    player: Player, expected_team: str, role: str, innings_id: int
) -> None:
    if player.team_name != expected_team:
        raise TeamMembershipError(
            f"{role} {player.id!r} is not in the required team "
            f"for innings {innings_id!r}"
        )
