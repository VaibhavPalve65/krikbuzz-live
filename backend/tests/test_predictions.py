from __future__ import annotations

import os
import threading
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import get_db
from app.auth.security import create_access_token, hash_password
from app.core import config
from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import Ball, Innings, Match, Player, Prediction, User
from app.domain.cricket import Delivery
from app.main import app
from app.services.delivery_service import record_delivery
from app.services.prediction_service import (
    DuplicatePredictionError,
    classify_bucket,
    score_prediction,
    settle_over_predictions,
)
from app.services.simulator import bootstrap_demo_match


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="prediction integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("prediction integration tests require TEST_DATABASE_URL")
    if TEST_DATABASE_URL == DATABASE_URL:
        pytest.fail("TEST_DATABASE_URL must differ from DATABASE_URL")
    engine = create_engine(TEST_DATABASE_URL)
    schema_created = False
    try:
        if engine.dialect.name != "postgresql":
            pytest.fail("TEST_DATABASE_URL must point to PostgreSQL")
        with engine.connect() as connection:
            if connection.execute(
                text("SELECT current_database()")
            ).scalar_one() != "krikbuzz_test":
                pytest.fail(
                    "TEST_DATABASE_URL must point to database 'krikbuzz_test'"
                )
            if set(inspect(connection).get_table_names(schema="public")) & set(
                Base.metadata.tables
            ):
                pytest.fail("test database already contains application tables")
        Base.metadata.create_all(engine)
        schema_created = True
        yield engine
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def context(test_engine, monkeypatch):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE predictions, balls, innings, players, "
                "chat_messages, users, matches RESTART IDENTITY CASCADE"
            )
        )
    monkeypatch.setattr(config, "JWT_SECRET_KEY", "test-only-secret-not-production-32")
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)

    def override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, factory
    finally:
        app.dependency_overrides.clear()


def _create_user(session: Session, email: str, role: str = "fan") -> User:
    user = User(
        email=email,
        password_hash=hash_password("correct horse battery staple"),
        name=email.split("@", 1)[0].title(),
        role=role,
    )
    session.add(user)
    session.flush()
    return user


def _seed_match(session: Session, match_id: str = "prediction-demo") -> Match:
    match = Match(id=match_id, name="Prediction Demo", status="live")
    innings = Innings(
        match=match,
        innings_number=1,
        batting_team="India",
        bowling_team="Australia",
        status="live",
    )
    match.players.extend(
        [
            Player(name="Batter", team_name="India", role="batter"),
            Player(name="Bowler", team_name="Australia", role="bowler"),
        ]
    )
    session.add(match)
    session.flush()
    assert innings.id is not None
    return match


def _complete_first_innings(session: Session, runs: int = 1) -> tuple[Match, Innings]:
    match = bootstrap_demo_match(session)
    innings = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id, Innings.innings_number == 1
        )
    )
    batters = session.scalars(
        select(Player)
        .where(Player.match_id == match.id, Player.team_name == "India")
        .order_by(Player.id)
    ).all()
    bowler = session.scalar(
        select(Player).where(
            Player.match_id == match.id, Player.team_name == "Australia"
        )
    )
    assert innings is not None and bowler is not None and len(batters) >= 10
    for index, batter in enumerate(batters[:10]):
        record_delivery(
            session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(
                batter_runs=runs if index == 0 else 0,
                wicket=True,
                wicket_type="bowled",
            ),
            dismissed_player_id=batter.id,
        )
    second = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id, Innings.innings_number == 2
        )
    )
    assert second is not None
    return match, second


def _token(user: User) -> str:
    return create_access_token(str(user.id))


def _submit(
    client: TestClient,
    token: str,
    *,
    match_id: str = "prediction-demo",
    innings: int = 1,
    over: int = 0,
    bucket: str = "6-10",
):
    return client.post(
        f"/api/matches/{match_id}/predictions",
        headers={"Authorization": f"Bearer {token}"},
        json={"innings": innings, "over": over, "bucket": bucket},
    )


def test_bucket_classification_and_scoring_rules() -> None:
    assert [classify_bucket(value) for value in (0, 5, 6, 10, 11)] == [
        "0-5",
        "0-5",
        "6-10",
        "6-10",
        "11+",
    ]
    assert score_prediction("6-10", "6-10") == 10
    assert score_prediction("0-5", "6-10") == 3
    assert score_prediction("0-5", "11+") == 0


@requires_test_database
def test_fan_prediction_accepts_all_valid_buckets(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        session.commit()
        match_id, token = match.id, _token(user)

    for index, bucket in enumerate(("0-5", "6-10", "11+")):
        response = _submit(client, token, match_id=match_id, over=index, bucket=bucket)
        assert response.status_code == 201
        assert response.json()["bucket"] == bucket


@requires_test_database
def test_prediction_authentication_roles_and_validation(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        admin = _create_user(session, "admin@example.com", role="admin")
        session.commit()
        match_id = match.id
        fan_token = _token(fan)
        admin_token = _token(admin)

    assert _submit(client, "malformed", match_id=match_id).status_code == 401
    assert _submit(client, admin_token, match_id=match_id).status_code == 403
    assert client.post(
        f"/api/matches/{match_id}/predictions",
        headers={"Authorization": f"Bearer {fan_token}"},
        json={"innings": 1, "over": 0, "bucket": "bad"},
    ).status_code == 422
    assert _submit(client, fan_token, match_id="missing").status_code == 404
    assert _submit(client, fan_token, match_id=match_id, innings=2).status_code == 404


@requires_test_database
@pytest.mark.parametrize("completed_state", ["innings", "match"])
def test_prediction_rejected_for_completed_innings_or_match(
    context, completed_state: str
) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        innings = session.scalar(
            select(Innings).where(
                Innings.match_id == match.id, Innings.innings_number == 1
            )
        )
        assert innings is not None
        if completed_state == "innings":
            innings.status = "completed"
        else:
            match.status = "completed"
        session.commit()
        match_id, token = match.id, _token(user)

    response = _submit(client, token, match_id=match_id)
    assert response.status_code == 409
    expected_detail = (
        "innings is not active"
        if completed_state == "innings"
        else "match is completed"
    )
    assert response.json()["detail"] == expected_detail
    with factory() as session:
        assert session.scalar(select(Prediction.id)) is None


@requires_test_database
def test_duplicate_prediction_is_rejected(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(user)

    assert _submit(client, token, match_id=match.id).status_code == 201
    assert _submit(client, token, match_id=match.id).status_code == 409


@requires_test_database
@pytest.mark.parametrize("extra_type", ["wide", "no_ball"])
def test_prediction_locks_when_first_illegal_delivery_starts_over(
    context, extra_type: str
) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        session.commit()
        match_id, token = match.id, _token(user)

    with factory() as session:
        innings = session.scalar(select(Innings).where(Innings.match_id == match_id))
        players = session.scalars(select(Player).where(Player.match_id == match_id)).all()
        assert innings is not None
        batter = next(player for player in players if player.team_name == "India")
        bowler = next(player for player in players if player.team_name == "Australia")
        record_delivery(
            session,
            match_id=match_id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(extra_runs=1, extra_type=extra_type),
        )
        session.commit()

    assert _submit(client, token, match_id=match_id).status_code == 409


@requires_test_database
def test_prediction_settlement_includes_extras_and_is_idempotent(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        session.commit()
        match_id, token = match.id, _token(user)

    assert _submit(client, token, match_id=match_id, bucket="6-10").status_code == 201
    with factory() as session:
        innings = session.scalar(select(Innings).where(Innings.match_id == match_id))
        players = session.scalars(select(Player).where(Player.match_id == match_id)).all()
        assert innings is not None
        batter = next(player for player in players if player.team_name == "India")
        bowler = next(player for player in players if player.team_name == "Australia")
        deliveries = [
            Delivery(),
            Delivery(),
            Delivery(),
            Delivery(),
            Delivery(extra_runs=1, extra_type="wide"),
            Delivery(batter_runs=5),
            Delivery(),
        ]
        for delivery in deliveries:
            record_delivery(
                session,
                match_id=match_id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=delivery,
            )
        session.commit()

        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.points == 10
        scored_at = prediction.scored_at

        from app.services.prediction_service import settle_over_predictions

        assert settle_over_predictions(
            session,
            match_id=match_id,
            innings_number=1,
            over_number=0,
        ) == 0
        session.commit()
        session.refresh(prediction)
        assert prediction.scored_at == scored_at


@requires_test_database
def test_partial_final_over_settlement_on_all_out(context) -> None:
    client, factory = context
    with factory() as session:
        bootstrap_demo_match(session)
        user = _create_user(session, "fan@example.com")
        batters = session.scalars(
            select(Player)
            .where(Player.match_id == "demo", Player.team_name == "India")
            .order_by(Player.id)
        ).all()
        bowler = session.scalar(
            select(Player).where(
                Player.match_id == "demo", Player.team_name == "Australia"
            )
        )
        innings = session.scalar(
            select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 1)
        )
        assert innings is not None and bowler is not None
        for batter in batters[:6]:
            record_delivery(
                session,
                match_id="demo",
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(wicket=True, wicket_type="bowled"),
                dismissed_player_id=batter.id,
            )
        session.commit()
        token = _token(user)

    assert _submit(client, token, match_id="demo", over=1, bucket="0-5").status_code == 201
    with factory() as session:
        innings = session.scalar(
            select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 1)
        )
        batters = session.scalars(
            select(Player)
            .where(Player.match_id == "demo", Player.team_name == "India")
            .order_by(Player.id)
        ).all()
        bowler = session.scalar(
            select(Player).where(
                Player.match_id == "demo", Player.team_name == "Australia"
            )
        )
        assert innings is not None and bowler is not None
        for batter in batters[6:10]:
            record_delivery(
                session,
                match_id="demo",
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(wicket=True, wicket_type="bowled"),
                dismissed_player_id=batter.id,
            )
        session.commit()
        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.points == 10
        assert prediction.scored_at is not None


@requires_test_database
def test_settlement_after_second_innings_reaches_target(context) -> None:
    client, factory = context
    with factory() as session:
        match, second = _complete_first_innings(session, runs=1)
        user = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(user)
        match_id = match.id

    assert _submit(
        client, token, match_id=match_id, innings=2, bucket="0-5"
    ).status_code == 201
    with factory() as session:
        batter = session.scalar(
            select(Player).where(
                Player.match_id == match_id, Player.team_name == "Australia"
            )
        )
        bowler = session.scalar(
            select(Player).where(
                Player.match_id == match_id, Player.team_name == "India"
            )
        )
        assert batter is not None and bowler is not None
        record_delivery(
            session,
            match_id=match_id,
            innings_id=second.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(batter_runs=2),
        )
        session.commit()
        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.points == 10
        assert prediction.scored_at is not None


@requires_test_database
def test_settlement_after_second_innings_all_out(context) -> None:
    client, factory = context
    with factory() as session:
        match, second = _complete_first_innings(session, runs=1)
        user = _create_user(session, "fan@example.com")
        batters = session.scalars(
            select(Player)
            .where(Player.match_id == match.id, Player.team_name == "Australia")
            .order_by(Player.id)
        ).all()
        bowler = session.scalar(
            select(Player).where(
                Player.match_id == match.id, Player.team_name == "India"
            )
        )
        assert len(batters) >= 10 and bowler is not None
        session.commit()
        token = _token(user)
        match_id = match.id

    assert _submit(
        client, token, match_id=match_id, innings=2, bucket="0-5"
    ).status_code == 201
    with factory() as session:
        second = session.scalar(
            select(Innings).where(
                Innings.match_id == match_id, Innings.innings_number == 2
            )
        )
        batters = session.scalars(
            select(Player)
            .where(Player.match_id == match_id, Player.team_name == "Australia")
            .order_by(Player.id)
        ).all()
        bowler = session.scalar(
            select(Player).where(
                Player.match_id == match_id, Player.team_name == "India"
            )
        )
        assert second is not None and len(batters) >= 10 and bowler is not None
        for batter in batters[:10]:
            record_delivery(
                session,
                match_id=match_id,
                innings_id=second.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(wicket=True, wicket_type="bowled"),
                dismissed_player_id=batter.id,
            )
        session.commit()
        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.points == 10
        assert prediction.scored_at is not None


@requires_test_database
def test_settlement_after_twenty_over_limit(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session)
        user = _create_user(session, "fan@example.com")
        session.commit()
        match_id, token = match.id, _token(user)

    with factory() as session:
        innings = session.scalar(select(Innings).where(Innings.match_id == match_id))
        players = session.scalars(select(Player).where(Player.match_id == match_id)).all()
        assert innings is not None
        batter = next(player for player in players if player.team_name == "India")
        bowler = next(player for player in players if player.team_name == "Australia")
        for _ in range(114):
            record_delivery(
                session,
                match_id=match_id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(),
            )
        session.commit()

    assert _submit(
        client, token, match_id=match_id, over=19, bucket="0-5"
    ).status_code == 201
    with factory() as session:
        innings = session.scalar(select(Innings).where(Innings.match_id == match_id))
        players = session.scalars(select(Player).where(Player.match_id == match_id)).all()
        assert innings is not None
        batter = next(player for player in players if player.team_name == "India")
        bowler = next(player for player in players if player.team_name == "Australia")
        for _ in range(6):
            record_delivery(
                session,
                match_id=match_id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(),
            )
        session.commit()
        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.points == 10
        assert prediction.scored_at is not None


@requires_test_database
def test_concurrent_duplicate_submissions_are_serialized(test_engine) -> None:
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE predictions, balls, innings, players, "
                "chat_messages, users, matches RESTART IDENTITY CASCADE"
            )
        )
    with factory() as seed_session:
        match = _seed_match(seed_session)
        user = _create_user(seed_session, "fan@example.com")
        seed_session.commit()
        ids = (match.id, user.id)

    first_session = factory()
    from app.services.prediction_service import create_prediction

    create_prediction(
        first_session,
        user=first_session.get(User, ids[1]),
        match_id=ids[0],
        innings_number=1,
        over_number=0,
        bucket="6-10",
    )
    result: dict[str, Exception] = {}

    def submit_second() -> None:
        with factory() as second_session:
            try:
                create_prediction(
                    second_session,
                    user=second_session.get(User, ids[1]),
                    match_id=ids[0],
                    innings_number=1,
                    over_number=0,
                    bucket="6-10",
                )
            except Exception as error:
                result["error"] = error

    worker = threading.Thread(target=submit_second)
    worker.start()
    first_session.commit()
    worker.join(timeout=10)
    first_session.close()
    assert not worker.is_alive()
    assert isinstance(result.get("error"), DuplicatePredictionError)


@requires_test_database
def test_leaderboards_are_match_scoped_and_deterministic(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session, "match-a")
        other_match = _seed_match(session, "match-b")
        alpha = _create_user(session, "alpha@example.com")
        beta = _create_user(session, "beta@example.com")
        now = datetime.now(timezone.utc)
        session.add_all(
            [
                Prediction(
                    user=alpha,
                    match=match,
                    innings_number=1,
                    over_number=0,
                    bucket="6-10",
                    points=10,
                    scored_at=now,
                ),
                Prediction(
                    user=beta,
                    match=match,
                    innings_number=1,
                    over_number=1,
                    bucket="0-5",
                    points=3,
                    scored_at=now,
                ),
                Prediction(
                    user=beta,
                    match=other_match,
                    innings_number=1,
                    over_number=0,
                    bucket="11+",
                    points=10,
                    scored_at=now,
                ),
            ]
        )
        session.commit()

    match_rows = client.get(f"/api/matches/{match.id}/leaderboard")
    global_rows = client.get("/api/leaderboard")
    assert match_rows.status_code == 200
    assert global_rows.status_code == 200
    assert match_rows.json() == [
        {
            "rank": 1,
            "name": "Alpha",
            "total_points": 10,
            "correct_predictions": 1,
            "total_settled_predictions": 1,
        },
        {
            "rank": 2,
            "name": "Beta",
            "total_points": 3,
            "correct_predictions": 0,
            "total_settled_predictions": 1,
        },
    ]
    assert [row["name"] for row in global_rows.json()] == ["Beta", "Alpha"]


@requires_test_database
def test_leaderboards_exclude_unsettled_and_tie_break_by_name(context) -> None:
    client, factory = context
    with factory() as session:
        match = _seed_match(session, "leaderboard-ties")
        alpha = _create_user(session, "alpha@example.com")
        beta = _create_user(session, "beta@example.com")
        hidden = _create_user(session, "hidden@example.com")
        now = datetime.now(timezone.utc)
        session.add_all(
            [
                Prediction(
                    user=alpha,
                    match=match,
                    innings_number=1,
                    over_number=0,
                    bucket="6-10",
                    points=10,
                    scored_at=now,
                ),
                Prediction(
                    user=beta,
                    match=match,
                    innings_number=1,
                    over_number=0,
                    bucket="6-10",
                    points=10,
                    scored_at=now,
                ),
                Prediction(
                    user=hidden,
                    match=match,
                    innings_number=1,
                    over_number=0,
                    bucket="6-10",
                    points=10,
                    scored_at=None,
                ),
            ]
        )
        session.commit()

    expected = [
        {
            "rank": 1,
            "name": "Alpha",
            "total_points": 10,
            "correct_predictions": 1,
            "total_settled_predictions": 1,
        },
        {
            "rank": 2,
            "name": "Beta",
            "total_points": 10,
            "correct_predictions": 1,
            "total_settled_predictions": 1,
        },
    ]
    assert client.get(f"/api/matches/{match.id}/leaderboard").json() == expected
    assert client.get("/api/leaderboard").json() == expected


@requires_test_database
def test_concurrent_settlement_is_serialized_and_idempotent(test_engine) -> None:
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE predictions, balls, innings, players, "
                "chat_messages, users, matches RESTART IDENTITY CASCADE"
            )
        )

    with factory() as session:
        match = _seed_match(session, "settlement-race")
        user = _create_user(session, "fan@example.com")
        innings = session.scalar(
            select(Innings).where(
                Innings.match_id == match.id, Innings.innings_number == 1
            )
        )
        players = session.scalars(
            select(Player).where(Player.match_id == match.id)
        ).all()
        assert innings is not None
        batter = next(player for player in players if player.team_name == "India")
        bowler = next(player for player in players if player.team_name == "Australia")
        session.add(
            Prediction(
                user=user,
                match=match,
                innings_number=1,
                over_number=0,
                bucket="0-5",
                points=0,
            )
        )
        for seq in range(1, 7):
            session.add(
                Ball(
                    match_id=match.id,
                    innings_id=innings.id,
                    batter_id=batter.id,
                    bowler_id=bowler.id,
                    seq=seq,
                    over_number=0,
                    delivery_number=seq,
                    batter_runs=0,
                    extra_runs=0,
                    total_runs=0,
                    is_legal=True,
                )
            )
        session.commit()

    barrier = threading.Barrier(2)
    results: list[int] = []

    def settle() -> None:
        with factory() as session:
            barrier.wait(timeout=10)
            results.append(
                settle_over_predictions(
                    session,
                    match_id="settlement-race",
                    innings_number=1,
                    over_number=0,
                )
            )
            session.commit()

    workers = [threading.Thread(target=settle) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
    assert all(not worker.is_alive() for worker in workers)
    assert sorted(results) == [0, 1]

    with factory() as session:
        prediction = session.scalar(select(Prediction))
        assert prediction is not None
        assert prediction.scored_at is not None
        assert prediction.points == 10


@requires_test_database
def test_demo_predictions_isolated_and_settled_across_innings_cycles(context) -> None:
    client, factory = context
    with factory() as session:
        bootstrap_demo_match(session)
        fan = _create_user(session, "cycle-fan@example.com")
        session.commit()
        token = _token(fan)

    # Innings 1 over 0: predict "0-5"
    assert _submit(client, token, match_id="demo", innings=1, over=0, bucket="0-5").status_code == 201

    # Complete innings 1 with 10 wickets (0 runs -> exact 10 pts)
    with factory() as session:
        _complete_first_innings(session, runs=0)
        session.commit()

    # Innings 2 over 0 (same fan, same over index!): predict "0-5"
    assert _submit(client, token, match_id="demo", innings=2, over=0, bucket="0-5").status_code == 201

    # Score 2 runs to win innings 2 and automatically start innings 3 (match stays live!)
    with factory() as session:
        inn2 = session.scalar(
            select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 2)
        )
        players = session.scalars(select(Player).where(Player.match_id == "demo")).all()
        assert inn2 is not None
        aus_batter = next(p for p in players if p.team_name == "Australia")
        ind_bowler = next(p for p in players if p.team_name == "India")
        record_delivery(
            session,
            match_id="demo",
            innings_id=inn2.id,
            batter_id=aus_batter.id,
            bowler_id=ind_bowler.id,
            delivery=Delivery(batter_runs=2),
        )
        session.commit()

    # Innings 3 over 0 (same fan, same over index!): allowed and isolated!
    assert _submit(client, token, match_id="demo", innings=3, over=0, bucket="6-10").status_code == 201
    # Duplicate inside innings 3 over 0 is still rejected.
    assert _submit(client, token, match_id="demo", innings=3, over=0, bucket="11+").status_code == 409

    # Complete innings 3 over 0 with 6 legal balls scoring 6 runs total (exact 10 pts).
    with factory() as session:
        inn3 = session.scalar(
            select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 3)
        )
        players = session.scalars(select(Player).where(Player.match_id == "demo")).all()
        assert inn3 is not None
        ind_batter = next(p for p in players if p.team_name == "India")
        aus_bowler = next(p for p in players if p.team_name == "Australia")
        for ball_index in range(6):
            record_delivery(
                session,
                match_id="demo",
                innings_id=inn3.id,
                batter_id=ind_batter.id,
                bowler_id=aus_bowler.id,
                delivery=Delivery(batter_runs=1),
            )
        session.commit()

    leaderboard = client.get("/api/matches/demo/leaderboard")
    assert leaderboard.status_code == 200
    assert leaderboard.json() == [
        {
            "rank": 1,
            "name": "Cycle-Fan",
            "total_points": 30,
            "correct_predictions": 3,
            "total_settled_predictions": 3,
        }
    ]
