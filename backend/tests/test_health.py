from fastapi.testclient import TestClient
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.main import app
from app.db.base import Base
from app.db.models import (
    Ball,
    BallCommentary,
    ChatMessage,
    Innings,
    Match,
    MatchCommentaryCursor,
    MatchQuestion,
    MatchQuestionAttempt,
    Player,
    Prediction,
    User,
)


client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_all_models_are_registered_with_base_metadata() -> None:
    assert set(Base.metadata.tables) == {
        "users",
        "matches",
        "players",
        "innings",
        "balls",
        "predictions",
        "chat_messages",
        "match_commentary_cursors",
        "ball_commentary",
        "match_questions",
        "match_question_attempts",
    }
    assert {
        User.__tablename__,
        Match.__tablename__,
        Player.__tablename__,
        Innings.__tablename__,
        Ball.__tablename__,
        Prediction.__tablename__,
        ChatMessage.__tablename__,
        MatchCommentaryCursor.__tablename__,
        BallCommentary.__tablename__,
        MatchQuestion.__tablename__,
        MatchQuestionAttempt.__tablename__,
    } == set(Base.metadata.tables)


def test_model_constraints_are_declared() -> None:
    balls_constraints = Ball.__table__.constraints
    prediction_constraints = Prediction.__table__.constraints
    user_constraints = User.__table__.constraints
    innings_constraints = Innings.__table__.constraints
    chat_constraints = ChatMessage.__table__.constraints

    assert any(
        isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_balls_match_seq"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_predictions_user_match_innings_over"
        for constraint in prediction_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_predictions_bucket"
        for constraint in prediction_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_users_role"
        for constraint in user_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_balls_runs_non_negative"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_balls_total_runs"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_balls_seq_positive"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_balls_delivery_number_positive"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, ForeignKeyConstraint)
        and constraint.name == "fk_balls_match_innings"
        for constraint in balls_constraints
    )
    assert any(
        isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_players_match_name"
        for constraint in Player.__table__.constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_innings_number_positive"
        for constraint in innings_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_predictions_points"
        for constraint in prediction_constraints
    )
    assert any(
        isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_chat_messages_moderation_status"
        for constraint in chat_constraints
    )


def test_model_relationships_are_wired() -> None:
    assert Match.players.property.back_populates == "match"
    assert Player.match.property.back_populates == "players"
    assert Ball.batter.property.back_populates == "batter_balls"
    assert Ball.bowler.property.back_populates == "bowler_balls"
    assert Ball.dismissed_player.property.back_populates == "dismissed_balls"
