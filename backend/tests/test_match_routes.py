from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import get_db
from app.db.base import Base
from app.db.models import Innings, Match, Player
from app.domain.cricket import Delivery
from app.main import app
from app.services.delivery_service import record_delivery


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="match API integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("match API integration tests require TEST_DATABASE_URL")
    engine = create_engine(TEST_DATABASE_URL)
    schema_created = False
    try:
        if engine.dialect.name != "postgresql":
            pytest.fail("TEST_DATABASE_URL must point to PostgreSQL")
        with engine.connect() as connection:
            database_name = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            if database_name != "krikbuzz_test":
                pytest.fail(
                    "TEST_DATABASE_URL must point to database 'krikbuzz_test'"
                )
            existing_tables = set(
                inspect(connection).get_table_names(schema="public")
            )
            if existing_tables & set(Base.metadata.tables):
                pytest.fail("test database already contains application tables")
        Base.metadata.create_all(engine)
        schema_created = True
        yield engine
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def api_client(test_engine):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE balls, innings, players, matches "
                "RESTART IDENTITY CASCADE"
            )
        )

    factory = sessionmaker(bind=test_engine, expire_on_commit=False)

    def override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def seeded_api_data(test_engine) -> None:
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with factory() as session:
        match = Match(id="api-demo", name="API Demo", status="live")
        innings = Innings(
            match=match,
            innings_number=1,
            batting_team="India",
            bowling_team="Australia",
            status="live",
        )
        batter = Player(
            match=match, name="API Batter", team_name="India", role="batter"
        )
        bowler = Player(
            match=match, name="API Bowler", team_name="Australia", role="bowler"
        )
        session.add(match)
        session.flush()
        record_delivery(
            session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(batter_runs=4),
        )
        record_delivery(
            session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(extra_runs=1, extra_type="wide"),
        )
        record_delivery(
            session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(extra_runs=1, extra_type="bye"),
        )
        session.commit()


@requires_test_database
def test_get_matches_includes_innings(api_client, seeded_api_data) -> None:
    response = api_client.get("/api/matches")

    assert response.status_code == 200
    assert response.json() == {
        "matches": [
            {
                "id": "api-demo",
                "name": "API Demo",
                "status": "live",
                "innings": [
                    {
                        "id": 1,
                        "innings_number": 1,
                        "batting_team": "India",
                        "bowling_team": "Australia",
                        "status": "live",
                    }
                ],
            }
        ]
    }


@requires_test_database
def test_unknown_match_returns_404(api_client) -> None:
    response = api_client.get("/api/matches/unknown/balls")
    scorecard_response = api_client.get("/api/matches/unknown/scorecard")

    assert response.status_code == 404
    assert scorecard_response.status_code == 404


@requires_test_database
def test_ball_history_filters_since_and_keeps_illegal_deliveries(
    api_client, seeded_api_data
) -> None:
    response = api_client.get("/api/matches/api-demo/balls?since=1")

    assert response.status_code == 200
    balls = response.json()["balls"]
    assert [ball["seq"] for ball in balls] == [2, 3]
    assert balls[0]["extra_type"] == "wide"
    assert balls[0]["is_legal"] is False
    assert balls[1]["extra_type"] == "bye"
    assert balls[1]["is_legal"] is True


@requires_test_database
def test_negative_since_is_rejected(api_client, seeded_api_data) -> None:
    response = api_client.get("/api/matches/api-demo/balls?since=-1")

    assert response.status_code == 422


@requires_test_database
def test_scorecard_reconstructs_persisted_deliveries(
    api_client, seeded_api_data
) -> None:
    response = api_client.get("/api/matches/api-demo/scorecard")

    assert response.status_code == 200
    scorecard = response.json()
    assert scorecard["match_id"] == "api-demo"
    assert scorecard["innings"][0] == {
        "id": 1,
        "innings_number": 1,
        "batting_team": "India",
        "bowling_team": "Australia",
        "status": "live",
        "score": 6,
        "wickets": 0,
        "legal_balls": 2,
        "overs": "0.2",
        "run_rate": 18.0,
    }
