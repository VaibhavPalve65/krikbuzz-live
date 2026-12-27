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
    CompletedInningsError,
    CompletedMatchError,
    DuplicateDismissalError,
    InningsNotFoundError,
    MatchNotFoundError,
    PlayerNotFoundError,
    TeamMembershipError,
    WicketConsistencyError,
    record_delivery,
    reconstruct_innings_score,
)
from app.services.simulator import (
    AUSTRALIA,
    DEMO_MATCH_ID,
    INDIA,
    bootstrap_demo_match,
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


def _seed_completed_first_innings(
    session: Session,
    first_innings_runs: int = 1,
    *,
    match_id: str = "standard-match",
) -> tuple[
    Match,
    Innings,
    Innings,
    list[Player],
    list[Player],
    Player,
    Player,
]:
    session.execute(
        text(
            "TRUNCATE TABLE balls, innings, players, matches "
            "RESTART IDENTITY CASCADE"
        )
    )
    match = Match(id=match_id, name="Standard Two-Innings Test", status="live")
    first_innings = Innings(
        match=match,
        innings_number=1,
        batting_team=INDIA,
        bowling_team=AUSTRALIA,
        status="live",
    )
    ind_players = [
        Player(
            match=match,
            name=f"IND {i}",
            team_name=INDIA,
            role="batter" if i < 6 else "bowler",
        )
        for i in range(11)
    ]
    aus_players = [
        Player(
            match=match,
            name=f"AUS {i}",
            team_name=AUSTRALIA,
            role="batter" if i < 6 else "bowler",
        )
        for i in range(11)
    ]
    session.add(match)
    session.add(first_innings)
    session.add_all(ind_players + aus_players)
    session.flush()
    batters = ind_players
    first_bowler = aus_players[-1]
    second_batters = aus_players
    second_bowler = ind_players[-1]
    assert len(batters) >= 10
    assert len(second_batters) >= 10
    assert first_bowler is not None
    assert second_bowler is not None
    for index, batter in enumerate(batters[:10]):
        record_delivery(
            session,
            match_id=match.id,
            innings_id=first_innings.id,
            batter_id=batter.id,
            bowler_id=first_bowler.id,
            delivery=Delivery(
                batter_runs=first_innings_runs if index == 0 else 0,
                wicket=True,
                wicket_type="bowled",
            ),
            dismissed_player_id=batter.id,
        )
    second_innings = session.scalar(
        select(Innings).where(
            Innings.match_id == match.id,
            Innings.innings_number == 2,
        )
    )
    assert second_innings is not None
    return (
        match,
        first_innings,
        second_innings,
        batters,
        second_batters,
        first_bowler,
        second_bowler,
    )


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


@pytest.mark.parametrize("completion", ["target", "all_out", "overs"])
def test_second_innings_completion_completes_match(
    db_session: Session, completion: str
) -> None:
    (
        match,
        _first,
        second,
        _first_batters,
        batters,
        _first_bowler,
        bowler,
    ) = _seed_completed_first_innings(
        db_session
    )

    if completion == "target":
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=second.id,
            batter_id=batters[0].id,
            bowler_id=bowler.id,
            delivery=Delivery(batter_runs=2),
        )
    elif completion == "all_out":
        for batter in batters[:10]:
            record_delivery(
                db_session,
                match_id=match.id,
                innings_id=second.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(wicket=True, wicket_type="bowled"),
                dismissed_player_id=batter.id,
            )
    else:
        for _ in range(120):
            record_delivery(
                db_session,
                match_id=match.id,
                innings_id=second.id,
                batter_id=batters[0].id,
                bowler_id=bowler.id,
                delivery=Delivery(),
            )

    db_session.refresh(match)
    db_session.refresh(second)
    assert match.status == "completed"
    assert second.status == "completed"
    assert db_session.scalar(
        select(text("count(*)")).select_from(Innings).where(
            Innings.match_id == match.id
        )
    ) == 2


def test_first_innings_completion_creates_only_second_innings(
    db_session: Session,
) -> None:
    (
        match,
        first,
        second,
        _first_batters,
        _second_batters,
        _first_bowler,
        _second_bowler,
    ) = _seed_completed_first_innings(
        db_session
    )

    assert first.status == "completed"
    assert second.status == "live"
    assert (second.batting_team, second.bowling_team) == (AUSTRALIA, INDIA)
    assert match.status == "live"


def test_tied_match_completes_without_creating_third_innings(
    db_session: Session,
) -> None:
    (
        match,
        _first,
        second,
        _first_batters,
        batters,
        _first_bowler,
        bowler,
    ) = _seed_completed_first_innings(
        db_session
    )
    record_delivery(
        db_session,
        match_id=match.id,
        innings_id=second.id,
        batter_id=batters[0].id,
        bowler_id=bowler.id,
        delivery=Delivery(batter_runs=1),
    )
    for batter in batters[:10]:
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=second.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=Delivery(wicket=True, wicket_type="bowled"),
            dismissed_player_id=batter.id,
        )

    assert match.status == "completed"
    assert db_session.scalar(
        select(text("count(*)")).select_from(Innings).where(
            Innings.match_id == match.id
        )
    ) == 2


def test_completed_innings_and_match_reject_deliveries(
    db_session: Session,
) -> None:
    (
        match,
        first,
        second,
        _first_batters,
        batters,
        _first_bowler,
        bowler,
    ) = _seed_completed_first_innings(
        db_session
    )
    with pytest.raises(CompletedInningsError):
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=first.id,
            batter_id=batters[0].id,
            bowler_id=bowler.id,
            delivery=Delivery(),
        )

    record_delivery(
        db_session,
        match_id=match.id,
        innings_id=second.id,
        batter_id=batters[0].id,
        bowler_id=bowler.id,
        delivery=Delivery(batter_runs=2),
    )
    with pytest.raises(CompletedMatchError):
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=second.id,
            batter_id=batters[0].id,
            bowler_id=bowler.id,
            delivery=Delivery(),
        )


def test_same_player_cannot_be_dismissed_twice(
    db_session: Session,
) -> None:
    match, innings, players = _seed_match(db_session)
    delivery = Delivery(wicket=True, wicket_type="bowled")
    record_delivery(
        db_session,
        match_id=match.id,
        innings_id=innings.id,
        batter_id=players["batter"].id,
        bowler_id=players["bowler"].id,
        delivery=delivery,
        dismissed_player_id=players["batter"].id,
    )

    with pytest.raises(DuplicateDismissalError):
        record_delivery(
            db_session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=players["other_batter"].id,
            bowler_id=players["bowler"].id,
            delivery=delivery,
            dismissed_player_id=players["batter"].id,
        )

def test_concurrent_second_innings_completion_has_one_winner(
    test_engine,
) -> None:
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE balls, innings, players, matches "
                "RESTART IDENTITY CASCADE"
            )
        )
    seed_factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with seed_factory() as seed_session:
        (
            match,
            _first,
            second,
            _first_batters,
            batters,
            _first_bowler,
            bowler,
        ) = _seed_completed_first_innings(
            seed_session
        )
        seed_session.commit()
        ids = (match.id, second.id, batters[0].id, bowler.id)

    first_session = seed_factory()
    record_delivery(
        first_session,
        match_id=ids[0],
        innings_id=ids[1],
        batter_id=ids[2],
        bowler_id=ids[3],
        delivery=Delivery(batter_runs=2),
    )
    result: dict[str, Exception] = {}

    def write_second() -> None:
        with seed_factory() as second_session:
            try:
                record_delivery(
                    second_session,
                    match_id=ids[0],
                    innings_id=ids[1],
                    batter_id=ids[2],
                    bowler_id=ids[3],
                    delivery=Delivery(batter_runs=2),
                )
            except Exception as error:  # pragma: no cover - asserted below
                result["error"] = error

    worker = threading.Thread(target=write_second)
    worker.start()
    first_session.commit()
    worker.join(timeout=10)
    first_session.close()

    assert not worker.is_alive()
    assert isinstance(result.get("error"), CompletedMatchError)


def test_demo_match_cycles_innings_two_to_three_and_four_to_five_with_targets(
    db_session: Session,
) -> None:
    db_session.execute(
        text(
            "TRUNCATE TABLE balls, innings, players, matches "
            "RESTART IDENTITY CASCADE"
        )
    )
    match = Match(id="demo", name="India AI Open Demo", status="live")
    first = Innings(
        match=match,
        innings_number=1,
        batting_team=INDIA,
        bowling_team=AUSTRALIA,
        status="live",
    )
    session_players = [
        Player(match=match, name=f"IND {i}", team_name=INDIA, role="batter" if i < 6 else "bowler")
        for i in range(11)
    ] + [
        Player(match=match, name=f"AUS {i}", team_name=AUSTRALIA, role="batter" if i < 6 else "bowler")
        for i in range(11)
    ]
    db_session.add(match)
    db_session.add(first)
    db_session.add_all(session_players)
    db_session.flush()

    ind_players = [p for p in session_players if p.team_name == INDIA]
    aus_players = [p for p in session_players if p.team_name == AUSTRALIA]

    def bowl_all_out(innings: Innings, batters: list[Player], bowler: Player, runs_first: int) -> None:
        for index, batter in enumerate(batters[:10]):
            record_delivery(
                db_session,
                match_id=match.id,
                innings_id=innings.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(
                    batter_runs=runs_first if index == 0 else 0,
                    wicket=True,
                    wicket_type="bowled",
                ),
                dismissed_player_id=batter.id,
            )

    # Innings 1: India scores 4 all out -> innings 2 created (target 5)
    bowl_all_out(first, ind_players, aus_players[-1], runs_first=4)
    db_session.refresh(match)
    db_session.refresh(first)
    assert match.status == "live"
    assert first.status == "completed"

    second = db_session.scalar(
        select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 2)
    )
    assert second is not None
    assert (second.batting_team, second.bowling_team, second.status) == (AUSTRALIA, INDIA, "live")

    # Innings 2: tie at 4 (not complete), then score 1 to reach target 5 -> innings 3 created
    record_delivery(
        db_session,
        match_id="demo",
        innings_id=second.id,
        batter_id=aus_players[0].id,
        bowler_id=ind_players[-1].id,
        delivery=Delivery(batter_runs=4),
    )
    db_session.refresh(second)
    assert second.status == "live"

    record_delivery(
        db_session,
        match_id="demo",
        innings_id=second.id,
        batter_id=aus_players[0].id,
        bowler_id=ind_players[-1].id,
        delivery=Delivery(batter_runs=1),
    )
    db_session.refresh(match)
    db_session.refresh(second)
    assert match.status == "live"
    assert second.status == "completed"

    third = db_session.scalar(
        select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 3)
    )
    assert third is not None
    assert (third.batting_team, third.bowling_team, third.status) == (INDIA, AUSTRALIA, "live")

    # Innings 3: India scores 10 all out -> innings 4 created (target 11, NOT innings 1's target 5!)
    bowl_all_out(third, ind_players, aus_players[-1], runs_first=10)
    db_session.refresh(match)
    db_session.refresh(third)
    assert match.status == "live"
    assert third.status == "completed"

    fourth = db_session.scalar(
        select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 4)
    )
    assert fourth is not None
    assert (fourth.batting_team, fourth.bowling_team, fourth.status) == (AUSTRALIA, INDIA, "live")

    # Innings 4: scoring 6 (> innings 1 target 5) must NOT complete innings 4; target is 11.
    record_delivery(
        db_session,
        match_id="demo",
        innings_id=fourth.id,
        batter_id=aus_players[0].id,
        bowler_id=ind_players[-1].id,
        delivery=Delivery(batter_runs=6),
    )
    db_session.refresh(fourth)
    assert fourth.status == "live"

    # Reaching 10 (tied) still live; reaching 11 completes innings 4 and starts innings 5.
    record_delivery(
        db_session,
        match_id="demo",
        innings_id=fourth.id,
        batter_id=aus_players[0].id,
        bowler_id=ind_players[-1].id,
        delivery=Delivery(batter_runs=4),
    )
    db_session.refresh(fourth)
    assert fourth.status == "live"

    record_delivery(
        db_session,
        match_id="demo",
        innings_id=fourth.id,
        batter_id=aus_players[0].id,
        bowler_id=ind_players[-1].id,
        delivery=Delivery(batter_runs=1),
    )
    db_session.refresh(match)
    db_session.refresh(fourth)
    assert match.status == "live"
    assert fourth.status == "completed"

    fifth = db_session.scalar(
        select(Innings).where(Innings.match_id == "demo", Innings.innings_number == 5)
    )
    assert fifth is not None
    assert (fifth.batting_team, fifth.bowling_team, fifth.status) == (INDIA, AUSTRALIA, "live")

    # All 25 historical balls retained with strictly increasing seq 1..25 across cycles.
    all_balls = db_session.scalars(
        select(Ball).where(Ball.match_id == "demo").order_by(Ball.seq)
    ).all()
    assert len(all_balls) == 25
    assert [ball.seq for ball in all_balls] == list(range(1, 26))
