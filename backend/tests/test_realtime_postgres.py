from __future__ import annotations

import json
import os

import psycopg
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import Innings, Match, Player
from app.domain.cricket import Delivery
from app.realtime.events import DELIVERY_NOTIFICATION_CHANNEL
from app.realtime.listener import _psycopg_url
from app.services.delivery_service import record_delivery


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="PostgreSQL realtime tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("PostgreSQL realtime tests require TEST_DATABASE_URL")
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


@requires_test_database
def test_cross_process_postgres_notification_is_visible_after_commit(test_engine):
    with psycopg.connect(_psycopg_url(TEST_DATABASE_URL), autocommit=True) as listener:
        listener.execute(f"LISTEN {DELIVERY_NOTIFICATION_CHANNEL}")
        with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
            match = Match(id="notify-demo", name="Notify", status="live")
            innings = Innings(
                match=match,
                innings_number=1,
                batting_team="India",
                bowling_team="Australia",
                status="live",
            )
            batter = Player(
                match=match, name="Batter", team_name="India", role="batter"
            )
            bowler = Player(
                match=match,
                name="Bowler",
                team_name="Australia",
                role="bowler",
            )
            session.add(match)
            session.flush()
            record_delivery(
                session,
                match_id=match.id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(),
            )
            session.commit()

        notification = next(listener.notifies(timeout=3.0))
        assert json.loads(notification.payload) == {
            "match_id": "notify-demo",
            "seq": 1,
        }


@requires_test_database
def test_rolled_back_delivery_produces_no_notification(test_engine):
    with psycopg.connect(_psycopg_url(TEST_DATABASE_URL), autocommit=True) as listener:
        listener.execute(f"LISTEN {DELIVERY_NOTIFICATION_CHANNEL}")
        with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
            match = Match(id="notify-rollback", name="Rollback", status="live")
            innings = Innings(
                match=match,
                innings_number=1,
                batting_team="India",
                bowling_team="Australia",
                status="live",
            )
            batter = Player(
                match=match, name="Rollback Batter", team_name="India", role="batter"
            )
            bowler = Player(
                match=match, name="Rollback Bowler", team_name="Australia", role="bowler"
            )
            session.add(match)
            session.flush()
            record_delivery(
                session,
                match_id=match.id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(),
            )
            session.rollback()

        assert next(listener.notifies(timeout=0.2), None) is None


@requires_test_database
def test_uncommitted_delivery_is_not_broadcast(test_engine):
    with psycopg.connect(_psycopg_url(TEST_DATABASE_URL), autocommit=True) as listener:
        listener.execute(f"LISTEN {DELIVERY_NOTIFICATION_CHANNEL}")
        with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
            match = Match(id="notify-uncommitted", name="Uncommitted", status="live")
            innings = Innings(
                match=match,
                innings_number=1,
                batting_team="India",
                bowling_team="Australia",
                status="live",
            )
            batter = Player(
                match=match, name="Uncommitted Batter", team_name="India", role="batter"
            )
            bowler = Player(
                match=match, name="Uncommitted Bowler", team_name="Australia", role="bowler"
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
            assert next(listener.notifies(timeout=0.2), None) is None
            session.rollback()

        assert next(listener.notifies(timeout=0.2), None) is None
