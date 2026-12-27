from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from threading import Event
from typing import Iterator

from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Ball, Innings, Match, Player
from app.domain.cricket import Delivery, InningsScore
from app.services.delivery_service import (
    CompletedMatchError,
    record_delivery,
    reconstruct_innings_score,
)
from app.services.match_format import (
    DEMO_INTERVAL_SECONDS,
    DEMO_MATCH_ID,
    MAX_DEMO_INTERVAL_SECONDS,
)


INDIA = "India"
AUSTRALIA = "Australia"
SIMULATOR_LOCK_KEY = "krikbuzz-live:demo-simulator"
logger = logging.getLogger(__name__)

_TEAM_PLAYERS = {
    INDIA: (
        "Rohit Sharma",
        "Shubman Gill",
        "Virat Kohli",
        "KL Rahul",
        "Shreyas Iyer",
        "Rishabh Pant",
        "Hardik Pandya",
        "Ravindra Jadeja",
        "Kuldeep Yadav",
        "Jasprit Bumrah",
        "Mohammed Siraj",
    ),
    AUSTRALIA: (
        "Travis Head",
        "David Warner",
        "Marnus Labuschagne",
        "Steve Smith",
        "Glenn Maxwell",
        "Josh Inglis",
        "Cameron Green",
        "Pat Cummins",
        "Mitchell Starc",
        "Adam Zampa",
        "Josh Hazlewood",
    ),
}


class SimulatorConfigurationError(RuntimeError):
    """Raised when the simulator is used with an unsupported database."""


class SimulatorLockUnavailable(RuntimeError):
    """Raised when a simulator worker cannot acquire the singleton lock."""


def bootstrap_demo_match(session: Session) -> Match:
    """Create or safely recover the always-live demo match idempotently.

    The caller owns the transaction. The function flushes new state but does
    not commit it, so it can be used safely during simulator startup. If the
    demo match was previously left ``completed``, it is reopened to ``live``
    and given its next numbered innings without deleting historical data.
    """
    match = session.scalar(
        select(Match).where(Match.id == DEMO_MATCH_ID).with_for_update()
    )
    if match is None:
        match = Match(
            id=DEMO_MATCH_ID,
            name="India AI Open 2026 Demo",
            status="live",
        )
        session.add(match)
        session.flush()
    elif match.status == "completed":
        match.status = "live"

    existing_players = {
        player.name: player
        for player in session.scalars(
            select(Player).where(Player.match_id == DEMO_MATCH_ID)
        )
    }
    for team_name, names in _TEAM_PLAYERS.items():
        for index, name in enumerate(names):
            desired_role = (
                "batter"
                if index < 6
                else "all_rounder"
                if index == 6
                else "bowler"
            )
            if name in existing_players:
                existing_players[name].role = desired_role
                continue
            session.add(
                Player(
                    match_id=DEMO_MATCH_ID,
                    name=name,
                    team_name=team_name,
                    role=desired_role,
                )
            )

    live_innings = session.scalar(
        select(Innings)
        .where(
            Innings.match_id == DEMO_MATCH_ID,
            Innings.status == "live",
        )
        .order_by(Innings.innings_number.desc())
    )
    if live_innings is None:
        latest_innings = session.scalar(
            select(Innings)
            .where(Innings.match_id == DEMO_MATCH_ID)
            .order_by(Innings.innings_number.desc())
        )
        if latest_innings is None:
            session.add(
                Innings(
                    match_id=DEMO_MATCH_ID,
                    innings_number=1,
                    batting_team=INDIA,
                    bowling_team=AUSTRALIA,
                    status="live",
                )
            )
        else:
            session.add(
                Innings(
                    match_id=DEMO_MATCH_ID,
                    innings_number=latest_innings.innings_number + 1,
                    batting_team=latest_innings.bowling_team,
                    bowling_team=latest_innings.batting_team,
                    status="live",
                )
            )

    session.flush()
    return match


class DeliveryGenerator:
    """Generate a deterministic, valid demo delivery stream.

    The cycle deliberately includes each supported delivery family, making a
    normal demo run visibly exercise boundaries, extras, and dismissals while
    keeping every generated input valid for the domain scoring engine.
    """

    _CYCLE = (
        Delivery(),
        Delivery(batter_runs=1),
        Delivery(batter_runs=2),
        Delivery(batter_runs=3),
        Delivery(batter_runs=4),
        Delivery(batter_runs=6),
        Delivery(extra_runs=1, extra_type="wide"),
        Delivery(batter_runs=1, extra_runs=1, extra_type="no_ball"),
        Delivery(extra_runs=1, extra_type="bye"),
        Delivery(extra_runs=1, extra_type="leg_bye"),
        Delivery(wicket=True, wicket_type="bowled"),
        Delivery(batter_runs=1),
    )

    def __init__(self) -> None:
        self._index = 0

    def next_delivery(self) -> Delivery:
        delivery = self._CYCLE[self._index % len(self._CYCLE)]
        self._index += 1
        delivery.validate()
        return delivery

    def resume_from_history(self, delivery_count: int) -> None:
        """Resume the deterministic cycle after persisted deliveries."""
        if delivery_count < 0:
            raise ValueError("delivery_count cannot be negative")
        self._index = delivery_count


def try_acquire_simulator_lock(connection) -> bool:
    """Try to acquire the process-wide PostgreSQL advisory lock."""
    locked = connection.execute(
        text("SELECT pg_try_advisory_lock(hashtext(:lock_key))"),
        {"lock_key": SIMULATOR_LOCK_KEY},
    ).scalar_one()
    return bool(locked)


def release_simulator_lock(connection) -> None:
    unlocked = connection.execute(
        text("SELECT pg_advisory_unlock(hashtext(:lock_key))"),
        {"lock_key": SIMULATOR_LOCK_KEY},
    ).scalar_one()
    if not unlocked:
        raise SimulatorLockUnavailable(
            "simulator advisory lock was not held by this connection"
        )


def _release_lock_and_close(connection, acquired: bool) -> None:
    if not acquired:
        try:
            connection.rollback()
        finally:
            connection.close()
        return

    try:
        release_simulator_lock(connection)
        connection.commit()
    except Exception:
        try:
            connection.rollback()
        except Exception:
            pass
        # A failed unlock must not let this PostgreSQL session return to the
        # pool with a session-level advisory lock still held.
        connection.invalidate()
        raise
    finally:
        connection.close()


@contextmanager
def simulator_lock(engine: Engine) -> Iterator[object]:
    """Hold the simulator advisory lock for the lifetime of a worker."""
    if engine.dialect.name != "postgresql":
        raise SimulatorConfigurationError(
            "the cricket simulator requires PostgreSQL advisory locks"
        )

    connection = engine.connect()
    acquired = False
    try:
        acquired = try_acquire_simulator_lock(connection)
        if not acquired:
            connection.rollback()
            raise SimulatorLockUnavailable(
                "another simulator worker already owns the advisory lock"
            )
        # The advisory-lock SELECT starts an implicit transaction. End it
        # before a Session is bound to this connection; the lock is session-
        # level and survives this COMMIT until explicitly released.
        connection.commit()
        yield connection
    finally:
        _release_lock_and_close(connection, acquired)


class CricketSimulator:
    """Persistent, restart-safe demo match simulator."""

    def __init__(
        self,
        engine: Engine,
        *,
        interval_seconds: float = DEMO_INTERVAL_SECONDS,
        delivery_generator: DeliveryGenerator | None = None,
    ) -> None:
        if interval_seconds <= 0 or interval_seconds > MAX_DEMO_INTERVAL_SECONDS:
            raise ValueError(
                "interval_seconds must be positive and at most "
                f"{MAX_DEMO_INTERVAL_SECONDS:g} seconds"
            )
        self.engine = engine
        self.interval_seconds = interval_seconds
        self.delivery_generator = delivery_generator or DeliveryGenerator()

    def run_once(self) -> bool:
        """Persist one delivery if this worker can acquire the singleton lock."""
        if self.engine.dialect.name != "postgresql":
            raise SimulatorConfigurationError(
                "the cricket simulator requires PostgreSQL"
            )

        connection = self.engine.connect()
        acquired = False
        try:
            acquired = try_acquire_simulator_lock(connection)
            if not acquired:
                connection.rollback()
                return False
            # Keep the session-level lock while giving the Session a clean
            # transaction boundary for the delivery transaction.
            connection.commit()
            with sessionmaker(
                bind=connection, expire_on_commit=False, autoflush=False
            )() as session:
                self._record_next_delivery(session)
                session.commit()
            return True
        finally:
            _release_lock_and_close(connection, acquired)

    def run_forever(self, stop_event: Event | None = None) -> None:
        """Run continuously until ``stop_event`` is set.

        Database failures roll back the current transaction and are retried on
        the next interval. The advisory lock and connection are always
        released during shutdown.
        """
        stop_event = stop_event or Event()
        while not stop_event.is_set():
            try:
                with simulator_lock(self.engine) as connection:
                    self._run_locked(connection, stop_event)
            except SimulatorLockUnavailable:
                # Another worker owns the lock. Do not generate or retry in a
                # way that could bypass the singleton ownership decision.
                return
            except CompletedMatchError as error:
                logger.info(
                    "Demo match has completed (%s); simulator idle until shutdown",
                    error,
                )
                stop_event.wait()
                return
            except SQLAlchemyError:
                # A disconnect invalidates the old connection and lock
                # session. Retry only by acquiring a fresh, confirmed lock.
                if stop_event.wait(self.interval_seconds):
                    return

    def _run_locked(self, connection, stop_event: Event) -> None:
        session_factory = sessionmaker(
            bind=connection, expire_on_commit=False, autoflush=False
        )
        with session_factory() as session:
            while not stop_event.is_set():
                started = time.monotonic()
                try:
                    self._record_next_delivery(session)
                    session.commit()
                except SQLAlchemyError as error:
                    try:
                        session.rollback()
                    except SQLAlchemyError:
                        connection.invalidate()
                        raise
                    if getattr(error, "connection_invalidated", False) or connection.invalidated:
                        connection.invalidate()
                        raise
                remaining = self.interval_seconds - (
                    time.monotonic() - started
                )
                if remaining > 0:
                    stop_event.wait(remaining)

    def _record_next_delivery(self, session: Session) -> None:
        match = bootstrap_demo_match(session)
        if match.status == "completed":
            raise CompletedMatchError(f"match {match.id!r} is completed")

        innings = self._current_innings(session, match.id)
        players = list(
            session.scalars(
                select(Player)
                .where(Player.match_id == match.id)
                .order_by(Player.id)
            )
        )
        dismissed_player_ids = set(
            session.scalars(
                select(Ball.dismissed_player_id).where(
                    Ball.match_id == match.id,
                    Ball.innings_id == innings.id,
                    Ball.dismissed_player_id.is_not(None),
                )
            )
        )
        persisted_delivery_count = session.scalar(
            select(func.count(Ball.id)).where(Ball.match_id == match.id)
        )
        resume_from_history = getattr(
            self.delivery_generator, "resume_from_history", None
        )
        if resume_from_history is not None:
            resume_from_history(int(persisted_delivery_count or 0))
        batters = [
            player
            for player in players
            if player.team_name == innings.batting_team
            and player.id not in dismissed_player_ids
        ]
        bowlers = [
            player
            for player in players
            if player.team_name == innings.bowling_team
            and player.role in {"bowler", "all_rounder"}
        ]
        if len(bowlers) < 5 or not batters:
            raise SimulatorConfigurationError(
                "the current innings does not have five eligible bowlers"
            )

        score = reconstruct_innings_score(
            session, match_id=match.id, innings_id=innings.id
        )
        delivery = self.delivery_generator.next_delivery()
        batter = batters[score.legal_balls % len(batters)]
        current_over = score.legal_balls // 6
        bowler = bowlers[current_over % len(bowlers)]
        dismissed_player_id = batter.id if delivery.wicket else None
        record_delivery(
            session,
            match_id=match.id,
            innings_id=innings.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            delivery=delivery,
            dismissed_player_id=dismissed_player_id,
        )
        score.add_delivery(delivery)


    @staticmethod
    def _current_innings(session: Session, match_id: str) -> Innings:
        innings = session.scalar(
            select(Innings)
            .where(Innings.match_id == match_id, Innings.status == "live")
            .order_by(Innings.innings_number.desc())
        )
        if innings is not None:
            return innings

        latest = session.scalar(
            select(Innings)
            .where(Innings.match_id == match_id)
            .order_by(Innings.innings_number.desc())
        )
        if latest is None:
            raise SimulatorConfigurationError("demo match has no innings")
        innings = Innings(
            match_id=match_id,
            innings_number=latest.innings_number + 1,
            batting_team=latest.bowling_team,
            bowling_team=latest.batting_team,
            status="live",
        )
        session.add(innings)
        session.flush()
        return innings
