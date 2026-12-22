import os
import threading

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import Ball, Innings, Match, Player
from app.domain.cricket import Delivery
from app.services.delivery_service import (
    InningsNotFoundError,
    MatchNotFoundError,
    PlayerNotFoundError,
    TeamMembershipError,
    WicketConsistencyError,
    record_delivery,
    reconstruct_innings_score,
)


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="database integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("database integration tests require TEST_DATABASE_URL")

    if TEST_DATABASE_URL == DATABASE_URL:
        pytest.fail("TEST_DATABASE_URL must differ from DATABASE_URL")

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
            application_tables = set(Base.metadata.tables)
            if existing_tables & application_tables:
                pytest.fail(
                    "test database already contains application tables"
                )

        Base.metadata.create_all(engine)
        schema_created = True
        yield engine
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def db_session(test_engine):
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with factory() as session:
        yield session
        session.rollback()


def _seed_match(session: Session, match_id: str = "service-test") -> tuple[Match, Innings, dict[str, Player]]:
    match = Match(id=match_id, name="Service Test", status="live")
    innings = Innings(
        match=match,
        innings_number=1,
        batting_team="Batting XI",
        bowling_team="Bowling XI",
        status="live",
    )
    players = {
        "batter": Player(match=match, name="Batter", team_name="Batting XI", role="batter"),
        "bowler": Player(match=match, name="Bowler", team_name="Bowling XI", role="bowler"),
        "other_batter": Player(match=match, name="Other Batter", team_name="Batting XI", role="batter"),
        "other_bowler": Player(match=match, name="Other Bowler", team_name="Bowling XI", role="bowler"),
    }
    session.add(match)
    session.flush()
    return match, innings, players


def test_record_delivery_persists_all_fields(db_session: Session) -> None:
    match, innings, players = _seed_match(db_session)

    ball = record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=Delivery(batter_runs=4),
    )

    assert ball.id is not None
    assert ball.seq == 1
    assert ball.over_number == 0
    assert ball.delivery_number == 1
    assert ball.total_runs == 4
    assert ball.is_legal is True


@pytest.mark.parametrize("relationship", ["missing_match", "wrong_innings"])
def test_invalid_match_or_innings_is_rejected(
    db_session: Session, relationship: str
) -> None:
    match, innings, players = _seed_match(db_session)

    with pytest.raises(MatchNotFoundError if relationship == "missing_match" else InningsNotFoundError):
        record_delivery(
            db_session,
            match_id="missing" if relationship == "missing_match" else match.id,
            innings_id=innings.id + 100 if relationship == "wrong_innings" else innings.id,
            batter_id=players["batter"].id,
            bowler_id=players["bowler"].id,
            delivery=Delivery(),
        )


@pytest.mark.parametrize("kind", ["batter", "bowler", "dismissed"])
def test_invalid_player_relationship_is_rejected(
    db_session: Session, kind: str
) -> None:
    match, innings, players = _seed_match(db_session)
    kwargs = {
        "match_id": match.id,
        "innings_id": innings.id,
        "batter_id": players["bowler"].id if kind == "batter" else players["batter"].id,
        "bowler_id": players["batter"].id if kind == "bowler" else players["bowler"].id,
        "delivery": Delivery(wicket=kind == "dismissed", wicket_type="bowled" if kind == "dismissed" else None),
        "dismissed_player_id": players["bowler"].id if kind == "dismissed" else None,
    }

    with pytest.raises(TeamMembershipError):
        record_delivery(db_session, **kwargs)


@pytest.mark.parametrize("dismissed_player_id,expected_error", [(None, WicketConsistencyError), (99999, PlayerNotFoundError)])
def test_wicket_and_dismissed_player_must_be_consistent(
    db_session: Session, dismissed_player_id: int | None, expected_error: type[Exception]
) -> None:
    match, innings, players = _seed_match(db_session)
    delivery = Delivery(wicket=True, wicket_type="bowled")

    with pytest.raises(expected_error):
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=players["batter"].id,
            bowler_id=players["bowler"].id,
            delivery=delivery,
            dismissed_player_id=dismissed_player_id,
        )


def test_sequence_and_legal_positions_ignore_illegal_deliveries(
    db_session: Session,
) -> None:
    match, innings, players = _seed_match(db_session)

    first = record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=Delivery(),
    )
    wide = record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=Delivery(extra_runs=1, extra_type="wide"),
    )
    second = record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=Delivery(batter_runs=2),
    )

    assert (first.seq, wide.seq, second.seq) == (1, 2, 3)
    assert (first.over_number, first.delivery_number) == (0, 1)
    assert (wide.over_number, wide.delivery_number) == (0, 2)
    assert (second.over_number, second.delivery_number) == (0, 2)


def test_concurrent_writers_for_same_match_get_distinct_sequences(test_engine) -> None:
    seed_factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with seed_factory() as seed_session:
        match, innings, players = _seed_match(seed_session, "concurrent-test")
        seed_session.commit()
        ids = (match.id, innings.id, players["batter"].id, players["bowler"].id)

    first_session = seed_factory()
    first = record_delivery(
        first_session,
        match_id=ids[0],
        innings_id=ids[1],
        batter_id=ids[2],
        bowler_id=ids[3],
        delivery=Delivery(),
    )
    result: dict[str, Ball] = {}

    def write_second() -> None:
        with seed_factory() as second_session:
            result["ball"] = record_delivery(
                second_session,
                match_id=ids[0],
                innings_id=ids[1],
                batter_id=ids[2],
                bowler_id=ids[3],
                delivery=Delivery(),
            )
            second_session.commit()

    worker = threading.Thread(target=write_second)
    worker.start()
    first_session.commit()
    worker.join(timeout=10)
    first_session.close()

    assert not worker.is_alive()
    assert first.seq == 1
    assert result["ball"].seq == 2


def test_reconstruct_score_from_persisted_balls(db_session: Session) -> None:
    match, innings, players = _seed_match(db_session)
    for delivery in [
        Delivery(batter_runs=2),
        Delivery(extra_runs=1, extra_type="wide"),
        Delivery(extra_runs=1, extra_type="bye"),
        Delivery(wicket=True, wicket_type="bowled"),
    ]:
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=players["batter"].id,
            bowler_id=players["bowler"].id,
            delivery=delivery,
            dismissed_player_id=players["batter"].id if delivery.wicket else None,
        )

    score = reconstruct_innings_score(
        db_session, match_id=match.id, innings_id=innings.id
    )

    assert (score.total_runs, score.batter_runs, score.extra_runs) == (4, 2, 2)
    assert (score.legal_balls, score.wickets) == (3, 1)


def test_caller_rollback_removes_flushed_delivery(db_session: Session) -> None:
    match, innings, players = _seed_match(db_session)
    record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=Delivery(batter_runs=6),
    )

    db_session.rollback()

    persisted_balls = db_session.scalars(
        select(Ball).where(
            Ball.match_id == match.id,
            Ball.innings_id == innings.id,
        )
    ).all()
    assert persisted_balls == []
