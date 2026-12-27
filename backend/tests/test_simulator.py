from __future__ import annotations

import logging
import os
from collections import Counter
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic, sleep

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import Ball, Innings, Match, Player
from app.domain.cricket import Delivery
from app.services.simulator import (
    AUSTRALIA,
    CompletedMatchError,
    DEMO_MATCH_ID,
    INDIA,
    CricketSimulator,
    DeliveryGenerator,
    bootstrap_demo_match,
    simulator_lock,
    try_acquire_simulator_lock,
    release_simulator_lock,
)
import app.services.simulator as simulator_module


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="simulator integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("simulator integration tests require TEST_DATABASE_URL")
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
            application_tables = set(Base.metadata.tables)
            existing_tables = set(
                inspect(connection).get_table_names(schema="public")
            )
            if existing_tables & application_tables:
                pytest.fail("test database already contains application tables")
        Base.metadata.create_all(engine)
        schema_created = True
        yield engine
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def clean_database(test_engine):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE balls, innings, players, matches "
                "RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def db_session(test_engine, clean_database):
    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        yield session
        session.rollback()


def test_delivery_generator_produces_valid_supported_deliveries() -> None:
    generator = DeliveryGenerator()
    deliveries = [generator.next_delivery() for _ in range(12)]

    for delivery in deliveries:
        delivery.validate()

    assert {delivery.extra_type for delivery in deliveries} >= {
        "wide",
        "no_ball",
        "bye",
        "leg_bye",
    }
    assert any(delivery.batter_runs in {4, 6} for delivery in deliveries)
    assert any(delivery.wicket for delivery in deliveries)


def test_delivery_generator_resumes_deterministic_cycle_from_history() -> None:
    original = DeliveryGenerator()
    deliveries = [original.next_delivery() for _ in range(6)]

    restarted = DeliveryGenerator()
    restarted.resume_from_history(6)
    expected = DeliveryGenerator()
    for _ in range(6):
        expected.next_delivery()

    assert restarted.next_delivery() == expected.next_delivery()
    assert deliveries[0] != restarted.next_delivery()


def test_failed_unlock_invalidates_connection(monkeypatch) -> None:
    class FakeConnection:
        def __init__(self) -> None:
            self.invalidated = False
            self.closed = False
            self.rollback_count = 0

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            self.rollback_count += 1

        def invalidate(self) -> None:
            self.invalidated = True

        def close(self) -> None:
            self.closed = True

    class FakeEngine:
        class dialect:
            name = "postgresql"

        def __init__(self, connection) -> None:
            self.connection = connection

        def connect(self):
            return self.connection

    connection = FakeConnection()
    monkeypatch.setattr(
        simulator_module,
        "try_acquire_simulator_lock",
        lambda _: True,
    )

    def fail_unlock(_):
        raise SQLAlchemyError("disconnect during unlock")

    monkeypatch.setattr(simulator_module, "release_simulator_lock", fail_unlock)

    with pytest.raises(SQLAlchemyError):
        with simulator_module.simulator_lock(FakeEngine(connection)):
            pass

    assert connection.invalidated is True
    assert connection.closed is True


def test_run_forever_stops_safely_after_database_disconnect(monkeypatch) -> None:
    class OneShotStopEvent:
        def __init__(self) -> None:
            self.wait_called = False

        def is_set(self) -> bool:
            return self.wait_called

        def wait(self, _timeout: float) -> bool:
            self.wait_called = True
            return True

    calls = 0

    @contextmanager
    def disconnected_lock(_engine):
        nonlocal calls
        calls += 1
        raise SQLAlchemyError("database disconnected")
        yield

    monkeypatch.setattr(simulator_module, "simulator_lock", disconnected_lock)
    stop_event = OneShotStopEvent()

    CricketSimulator(object(), interval_seconds=0.01).run_forever(stop_event)

    assert calls == 1
    assert stop_event.is_set() is True


@requires_test_database
def test_bootstrap_is_idempotent(db_session: Session) -> None:
    bootstrap_demo_match(db_session)
    db_session.commit()
    bootstrap_demo_match(db_session)
    db_session.commit()

    assert db_session.scalar(
        select(Match).where(Match.id == DEMO_MATCH_ID)
    ) is not None
    assert db_session.scalar(
        select(text("count(*)")).select_from(Player).where(
            Player.match_id == DEMO_MATCH_ID
        )
    ) == 22
    assert db_session.scalar(
        select(text("count(*)")).select_from(Innings).where(
            Innings.match_id == DEMO_MATCH_ID
        )
    ) == 1


@requires_test_database
def test_run_once_persistence_is_visible_to_independent_connection(
    test_engine, clean_database
) -> None:
    CricketSimulator(test_engine).run_once()

    with test_engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM balls WHERE match_id = :match_id"),
            {"match_id": DEMO_MATCH_ID},
        ).scalar_one()
        assert count == 1


@requires_test_database
def test_sequence_progresses_across_separate_run_once_calls(
    test_engine, clean_database
) -> None:
    simulator = CricketSimulator(test_engine)
    simulator.run_once()
    simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        balls = session.scalars(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID)
            .order_by(Ball.seq)
        ).all()
        assert [ball.seq for ball in balls] == [1, 2]
        assert [ball.total_runs for ball in balls] == [0, 1]


@requires_test_database
def test_every_team_has_five_eligible_bowlers(
    db_session: Session,
) -> None:
    bootstrap_demo_match(db_session)
    for team_name in (INDIA, AUSTRALIA):
        bowlers = db_session.scalars(
            select(Player).where(
                Player.match_id == DEMO_MATCH_ID,
                Player.team_name == team_name,
                Player.role.in_(("bowler", "all_rounder")),
            )
        ).all()
        assert len(bowlers) == 5


@requires_test_database
def test_same_bowler_is_used_throughout_each_over(
    test_engine, clean_database
) -> None:
    simulator = CricketSimulator(test_engine)
    for _ in range(9):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        balls = session.scalars(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID)
            .order_by(Ball.seq)
        ).all()
        by_over: dict[int, set[int]] = {}
        for ball in balls:
            by_over.setdefault(ball.over_number, set()).add(ball.bowler_id)
        assert by_over[0]
        assert by_over[1]
        assert len(by_over[0]) == 1
        assert len(by_over[1]) == 1


@requires_test_database
def test_bowler_changes_between_overs(
    test_engine, clean_database
) -> None:
    simulator = CricketSimulator(test_engine)
    for _ in range(13):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        first_over_bowler = session.scalar(
            select(Ball.bowler_id).where(
                Ball.match_id == DEMO_MATCH_ID,
                Ball.over_number == 0,
            )
        )
        second_over_bowler = session.scalar(
            select(Ball.bowler_id).where(
                Ball.match_id == DEMO_MATCH_ID,
                Ball.over_number == 1,
            )
        )
        assert first_over_bowler != second_over_bowler


@requires_test_database
def test_no_consecutive_overs_and_maximum_four_overs_per_bowler(
    test_engine, clean_database
) -> None:
    class DotBallGenerator:
        def next_delivery(self) -> Delivery:
            return Delivery()

    simulator = CricketSimulator(
        test_engine, delivery_generator=DotBallGenerator()
    )
    for _ in range(120):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        over_bowlers = []
        for over_number in range(20):
            bowler_id = session.scalar(
                select(Ball.bowler_id).where(
                    Ball.match_id == DEMO_MATCH_ID,
                    Ball.innings_id == 1,
                    Ball.over_number == over_number,
                )
            )
            over_bowlers.append(bowler_id)
        assert all(
            current != previous
            for previous, current in zip(over_bowlers, over_bowlers[1:])
        )
        assert max(Counter(over_bowlers).values()) <= 4


@requires_test_database
def test_simulator_persists_illegal_delivery_without_advancing_legal_ball(
    test_engine, clean_database
) -> None:
    simulator = CricketSimulator(test_engine)
    for _ in range(8):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        wide = session.scalar(
            select(Ball).where(
                Ball.match_id == DEMO_MATCH_ID,
                Ball.extra_type == "wide",
            )
        )
        next_ball = session.scalar(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID, Ball.seq == 8)
        )
        assert wide is not None
        assert wide.is_legal is False
        assert (wide.over_number, wide.delivery_number) == (1, 1)
        assert next_ball is not None
        assert (next_ball.over_number, next_ball.delivery_number) == (1, 1)


@requires_test_database
def test_simulator_starts_next_innings_after_ten_wickets(
    test_engine, clean_database
) -> None:
    class WicketGenerator:
        def next_delivery(self) -> Delivery:
            return Delivery(wicket=True, wicket_type="bowled")

    simulator = CricketSimulator(
        test_engine, delivery_generator=WicketGenerator()
    )
    for _ in range(10):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        innings = session.scalars(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number)
        ).all()
        assert [(item.innings_number, item.status) for item in innings] == [
            (1, "completed"),
            (2, "live"),
        ]
        dismissed_player_ids = [
            ball.dismissed_player_id
            for ball in session.scalars(
                select(Ball).where(Ball.innings_id == innings[0].id)
            )
        ]
        assert len(dismissed_player_ids) == 10
        assert len(set(dismissed_player_ids)) == 10
        assert (innings[1].batting_team, innings[1].bowling_team) == (
            AUSTRALIA,
            INDIA,
        )


@requires_test_database
def test_simulator_starts_next_innings_after_twenty_overs(
    test_engine, clean_database
) -> None:
    class TwentyOverGenerator:
        def __init__(self) -> None:
            self.index = 0

        def next_delivery(self) -> Delivery:
            phase = self.index % 10
            self.index += 1
            if phase == 6:
                return Delivery(extra_runs=1, extra_type="wide")
            if phase == 7:
                return Delivery(
                    batter_runs=1, extra_runs=1, extra_type="no_ball"
                )
            return Delivery()

    simulator = CricketSimulator(
        test_engine, delivery_generator=TwentyOverGenerator()
    )
    for _ in range(150):
        simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        innings = session.scalars(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number)
        ).all()
        first_innings_balls = session.scalars(
            select(Ball)
            .where(Ball.innings_id == innings[0].id)
            .order_by(Ball.seq)
        ).all()
        assert innings[0].status == "completed"
        assert innings[1].status == "live"
        assert sum(ball.is_legal for ball in first_innings_balls) == 120
        assert any(not ball.is_legal for ball in first_innings_balls)
        assert (innings[1].batting_team, innings[1].bowling_team) == (
            AUSTRALIA,
            INDIA,
        )
        illegal_positions = [
            (ball.over_number, ball.delivery_number)
            for ball in first_innings_balls
            if not ball.is_legal
        ]
        assert illegal_positions
        assert all(position[1] <= 6 for position in illegal_positions)


@requires_test_database
def test_simulator_recovers_already_completed_demo_match_idempotently(
    test_engine, clean_database
) -> None:
    class WicketGenerator:
        def next_delivery(self) -> Delivery:
            return Delivery(wicket=True, wicket_type="bowled")

    simulator = CricketSimulator(
        test_engine, delivery_generator=WicketGenerator()
    )
    for _ in range(20):
        simulator.run_once()

    # Simulate a legacy pre-fix database where demo was left completed after innings 2.
    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        match = session.scalar(select(Match).where(Match.id == DEMO_MATCH_ID))
        assert match is not None
        match.status = "completed"
        innings_rows = session.scalars(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number)
        ).all()
        assert len(innings_rows) == 3
        innings_rows[2].status = "completed"
        session.delete(innings_rows[2])
        session.commit()

    # Recover twice to prove idempotency: reopens match and creates only innings 3.
    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        bootstrap_demo_match(session)
        session.commit()
    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        bootstrap_demo_match(session)
        session.commit()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        assert session.scalar(
            select(Match.status).where(Match.id == DEMO_MATCH_ID)
        ) == "live"
        innings_rows = session.scalars(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number)
        ).all()
        assert [
            (inn.innings_number, inn.batting_team, inn.bowling_team, inn.status)
            for inn in innings_rows
        ] == [
            (1, INDIA, AUSTRALIA, "completed"),
            (2, AUSTRALIA, INDIA, "completed"),
            (3, INDIA, AUSTRALIA, "live"),
        ]

    # Resuming simulation writes seq 21 in innings 3 and retains balls 1..20.
    restarted = CricketSimulator(
        test_engine, delivery_generator=WicketGenerator()
    )
    assert restarted.run_once() is True
    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        balls = session.scalars(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID)
            .order_by(Ball.seq)
        ).all()
        assert [ball.seq for ball in balls] == list(range(1, 22))
        assert balls[-1].innings_id == innings_rows[2].id


def test_simulator_rejects_interval_above_three_seconds() -> None:
    CricketSimulator(object(), interval_seconds=3.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at most 3 seconds"):
        CricketSimulator(object(), interval_seconds=3.01)  # type: ignore[arg-type]


@requires_test_database
def test_session_lock_remains_held_across_commits(test_engine, clean_database) -> None:
    with simulator_lock(test_engine) as connection:
        connection.execute(text("SELECT 1"))
        connection.commit()
        with test_engine.connect() as competing_connection:
            assert try_acquire_simulator_lock(competing_connection) is False
            competing_connection.rollback()


@requires_test_database
def test_lock_is_released_after_shutdown(test_engine, clean_database) -> None:
    with simulator_lock(test_engine):
        pass

    with test_engine.connect() as connection:
        assert try_acquire_simulator_lock(connection) is True
        release_simulator_lock(connection)
        connection.commit()


@requires_test_database
def test_run_forever_commits_and_stops_gracefully(
    test_engine, clean_database
) -> None:
    stop_event = Event()
    simulator = CricketSimulator(test_engine, interval_seconds=0.01)
    worker = Thread(
        target=simulator.run_forever,
        args=(stop_event,),
        daemon=True,
    )
    worker.start()
    deadline = monotonic() + 3
    count = 0
    while monotonic() < deadline:
        with test_engine.connect() as connection:
            count = connection.execute(
                text("SELECT count(*) FROM balls WHERE match_id = :match_id"),
                {"match_id": DEMO_MATCH_ID},
            ).scalar_one()
        if count >= 2:
            break
        sleep(0.02)

    stop_event.set()
    worker.join(timeout=3)

    assert count >= 2
    assert not worker.is_alive()


@requires_test_database
def test_no_duplicate_simulator_workers(test_engine, clean_database) -> None:
    simulator = CricketSimulator(test_engine)
    with simulator_lock(test_engine):
        assert simulator.run_once() is False


@requires_test_database
def test_dismissed_players_are_not_selected_again_in_an_innings(
    test_engine, clean_database
) -> None:
    class WicketGenerator:
        def next_delivery(self) -> Delivery:
            return Delivery(wicket=True, wicket_type="bowled")

    simulator = CricketSimulator(
        test_engine, delivery_generator=WicketGenerator()
    )
    simulator.run_once()
    simulator.run_once()

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        balls = session.scalars(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID, Ball.innings_id == 1)
            .order_by(Ball.seq)
        ).all()
        assert len({ball.batter_id for ball in balls}) == 2
        assert balls[0].batter_id != balls[1].batter_id


def test_run_forever_waits_idle_after_completed_match_and_releases_lock(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.simulator")
    events: list[str] = []
    lock_released = Event()
    lock_acquisitions = 0

    @contextmanager
    def fake_lock(_engine):
        nonlocal lock_acquisitions
        lock_acquisitions += 1
        events.append("lock:acquired")
        try:
            yield object()
        finally:
            events.append("lock:released")
            lock_released.set()

    def fake_run_locked(_self, _connection, _stop_event: Event) -> None:
        events.append("run:completed")
        raise CompletedMatchError("match 'demo' is completed")

    monkeypatch.setattr(simulator_module, "simulator_lock", fake_lock)
    monkeypatch.setattr(CricketSimulator, "_run_locked", fake_run_locked)

    stop_event = Event()
    simulator = CricketSimulator(object(), interval_seconds=0.01)  # type: ignore[arg-type]
    thread = Thread(target=simulator.run_forever, args=(stop_event,), daemon=True)
    thread.start()

    assert lock_released.wait(timeout=2.0)
    deadline = monotonic() + 2.0
    while "Demo match has completed" not in caplog.text and monotonic() < deadline:
        sleep(0.01)

    # Remains alive and idle without re-acquiring the lock or restarting.
    sleep(0.05)
    assert thread.is_alive() is True
    assert lock_acquisitions == 1
    assert events == ["lock:acquired", "run:completed", "lock:released"]
    assert "Demo match has completed" in caplog.text

    stop_event.set()
    thread.join(timeout=2.0)
    assert thread.is_alive() is False
    assert lock_acquisitions == 1


@requires_test_database
def test_simulator_continues_across_completed_two_innings_cycle_and_releases_lock(
    test_engine,
    clean_database,
) -> None:
    class WicketGenerator:
        def next_delivery(self) -> Delivery:
            return Delivery(wicket=True, wicket_type="bowled")

    stop_event = Event()
    simulator = CricketSimulator(
        test_engine, interval_seconds=0.01, delivery_generator=WicketGenerator()
    )
    thread = Thread(target=simulator.run_forever, args=(stop_event,), daemon=True)
    thread.start()

    deadline = monotonic() + 5.0
    count = 0
    while monotonic() < deadline:
        with test_engine.connect() as connection:
            count = connection.execute(
                text("SELECT count(*) FROM balls WHERE match_id = :match_id"),
                {"match_id": DEMO_MATCH_ID},
            ).scalar_one()
        if count >= 25:
            break
        sleep(0.02)

    stop_event.set()
    thread.join(timeout=3.0)
    assert thread.is_alive() is False
    assert count >= 25

    with sessionmaker(bind=test_engine, expire_on_commit=False)() as session:
        match = session.scalar(select(Match).where(Match.id == DEMO_MATCH_ID))
        assert match is not None and match.status == "live"
        innings_rows = session.scalars(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number)
        ).all()
        assert len(innings_rows) >= 3
        assert innings_rows[0].status == "completed"
        assert innings_rows[1].status == "completed"
        assert innings_rows[-1].status == "live"
        balls = session.scalars(
            select(Ball)
            .where(Ball.match_id == DEMO_MATCH_ID)
            .order_by(Ball.seq)
        ).all()
        assert [ball.seq for ball in balls] == list(range(1, len(balls) + 1))

    # Advisory lock is released after graceful shutdown.
    with test_engine.connect() as connection:
        assert try_acquire_simulator_lock(connection) is True
        release_simulator_lock(connection)
        connection.commit()
