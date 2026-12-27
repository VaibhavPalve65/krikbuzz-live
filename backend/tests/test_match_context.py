from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import Innings, Match, Player
from app.domain.cricket import Delivery
from app.services.delivery_service import record_delivery
from app.services.match_context import (
    MatchContextNotFoundError,
    build_match_snapshot,
)


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="match context integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("match context tests require TEST_DATABASE_URL")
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
                pytest.fail("TEST_DATABASE_URL must point to krikbuzz_test")
            if set(inspect(connection).get_table_names(schema="public")) & set(
                Base.metadata.tables
            ):
                pytest.fail("Test database already contains application tables")
        Base.metadata.create_all(engine)
        schema_created = True
        yield engine
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def session_factory(test_engine):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE match_questions, ball_commentary, "
                "match_commentary_cursors, predictions, balls, innings, "
                "players, chat_messages, users, matches "
                "RESTART IDENTITY CASCADE"
            )
        )
    return sessionmaker(bind=test_engine, expire_on_commit=False)


def _seed_teams(session, match_id: str = "ctx-demo"):
    match = Match(id=match_id, name="Context Demo", status="live")
    inn1 = Innings(
        match=match,
        innings_number=1,
        batting_team="India",
        bowling_team="Australia",
        status="live",
    )
    ind1 = Player(match=match, name="Rohit Sharma", team_name="India", role="batter")
    ind2 = Player(match=match, name="Virat Kohli", team_name="India", role="batter")
    aus1 = Player(match=match, name="Pat Cummins", team_name="Australia", role="bowler")
    session.add(match)
    session.flush()
    return match, inn1, ind1, ind2, aus1


def test_snapshot_computes_exact_cricket_stats_and_point_in_time(session_factory):
    with session_factory() as session:
        match, inn1, rohit, virat, cummins = _seed_teams(session)

        # seq 1: 4 runs
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(batter_runs=4),
        )
        # seq 2: wide (not ball faced, +1 run conceded)
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(extra_runs=1, extra_type="wide"),
        )
        # seq 3: no-ball + 2 batter runs (ball faced, +3 runs conceded)
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(batter_runs=2, extra_runs=1, extra_type="no_ball"),
        )
        # seq 4: leg bye (ball faced, NOT conceded by bowler)
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(extra_runs=2, extra_type="leg_bye"),
        )
        # seq 5: run out (NOT credited to bowler)
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(wicket=True, wicket_type="run_out"),
            dismissed_player_id=rohit.id,
        )
        # seq 6: bowled (credited to bowler)
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=virat.id,
            bowler_id=cummins.id,
            delivery=Delivery(wicket=True, wicket_type="bowled"),
            dismissed_player_id=virat.id,
        )
        session.commit()

        full = build_match_snapshot(session, match.id)
        assert full.snapshot_seq == 6
        inn_data = full.data["innings"][0]
        assert inn_data["score"] == 10
        assert inn_data["wickets"] == 2
        assert inn_data["legal_balls"] == 4
        assert inn_data["overs"] == "0.4"
        assert inn_data["extras_breakdown"] == {
            "wide": 1,
            "no_ball": 1,
            "bye": 0,
            "leg_bye": 2,
        }

        rohit_stat = next(
            b for b in full.data["batting_stats"] if b["name"] == "Rohit Sharma"
        )
        assert rohit_stat["runs"] == 6
        assert rohit_stat["balls_faced"] == 4  # 4, nb, lb, run_out (wide excluded)
        assert rohit_stat["fours"] == 1
        assert rohit_stat["out"] is True
        assert rohit_stat["dismissal_type"] == "run_out"
        assert rohit_stat["dismissed_by_bowler"] is None

        cummins_stat = full.data["bowling_stats"][0]
        assert cummins_stat["legal_balls"] == 4
        assert cummins_stat["runs_conceded"] == 8  # 4 + 1(w) + 2+1(nb)
        assert cummins_stat["wickets"] == 1  # only bowled, not run_out
        assert cummins_stat["wides"] == 1
        assert cummins_stat["no_balls"] == 1

        # Point-in-time snapshot excludes future deliveries
        early = build_match_snapshot(session, match.id, up_to_seq=2)
        assert early.snapshot_seq == 2
        assert early.data["innings"][0]["score"] == 5
        assert len(early.data["balls"]) == 2
        assert early.data["wickets"] == []

        # Citation validation keeps real refs and drops hallucinated ones
        cleaned = full.validate_citations(
            [
                {"kind": "match", "ref": match.id},
                {"kind": "innings", "ref": "innings:1"},
                {"kind": "ball", "ref": "seq:6"},
                {"kind": "ball", "ref": "seq:999"},
                {"kind": "player", "ref": "Rohit Sharma"},
                {"kind": "player", "ref": "Ghost Player"},
                {"kind": "over", "ref": "innings:1:over:0"},
                {"kind": "over", "ref": "innings:1:over:9"},
                {"kind": "innings", "ref": "innings:1"},  # duplicate
            ]
        )
        assert cleaned == [
            {"kind": "match", "ref": match.id},
            {"kind": "innings", "ref": "innings:1"},
            {"kind": "ball", "ref": "seq:6"},
            {"kind": "player", "ref": "Rohit Sharma"},
            {"kind": "over", "ref": "innings:1:over:0"},
        ]

        with pytest.raises(MatchContextNotFoundError):
            build_match_snapshot(session, "does-not-exist")


def test_snapshot_computes_chase_target_and_result(session_factory):
    with session_factory() as session:
        match, inn1, rohit, _virat, cummins = _seed_teams(session, "chase-demo")
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn1.id,
            batter_id=rohit.id,
            bowler_id=cummins.id,
            delivery=Delivery(batter_runs=4),
        )
        inn1.status = "completed"
        inn2 = Innings(
            match=match,
            innings_number=2,
            batting_team="Australia",
            bowling_team="India",
            status="live",
        )
        ind_bowler = Player(
            match=match, name="Jasprit Bumrah", team_name="India", role="bowler"
        )
        session.add_all([inn2, ind_bowler])
        session.flush()
        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn2.id,
            batter_id=cummins.id,
            bowler_id=ind_bowler.id,
            delivery=Delivery(batter_runs=2),
        )
        session.flush()
        mid_chase = build_match_snapshot(session, match.id)
        assert mid_chase.data["innings"][1]["target"] == 5
        assert mid_chase.data["innings"][1]["runs_needed"] == 3
        assert mid_chase.data["innings"][1]["balls_remaining"] == 119
        assert mid_chase.data["match"]["result"] is None

        record_delivery(
            session,
            match_id=match.id,
            innings_id=inn2.id,
            batter_id=cummins.id,
            bowler_id=ind_bowler.id,
            delivery=Delivery(batter_runs=4),
        )
        session.commit()

        finished = build_match_snapshot(session, match.id)
        assert finished.data["match"]["status"] == "completed"
        assert finished.data["match"]["result"] == "Australia won by 10 wickets"


def test_demo_snapshot_targets_and_latest_cycle_grounding_across_cycles(
    session_factory,
) -> None:
    with session_factory() as session:
        match = Match(id="demo", name="India AI Open Demo", status="live")
        inn1 = Innings(
            match=match,
            innings_number=1,
            batting_team="India",
            bowling_team="Australia",
            status="live",
        )
        ind_batters = [
            Player(match=match, name=f"IND {i}", team_name="India", role="batter")
            for i in range(11)
        ]
        aus_batters = [
            Player(match=match, name=f"AUS {i}", team_name="Australia", role="batter")
            for i in range(11)
        ]
        session.add(match)
        session.add(inn1)
        session.add_all(ind_batters + aus_batters)
        session.flush()

        # Innings 1: 4 runs all out -> innings 2 created (target 5)
        for idx, batter in enumerate(ind_batters[:10]):
            record_delivery(
                session,
                match_id="demo",
                innings_id=inn1.id,
                batter_id=batter.id,
                bowler_id=aus_batters[-1].id,
                delivery=Delivery(
                    batter_runs=4 if idx == 0 else 0,
                    wicket=True,
                    wicket_type="bowled",
                ),
                dismissed_player_id=batter.id,
            )
        inn2 = session.scalar(
            text("SELECT id FROM innings WHERE match_id = 'demo' AND innings_number = 2")
        )
        assert inn2 is not None
        # Innings 2: 6 runs -> completes cycle 1, creates innings 3
        win_ball_inn2 = record_delivery(
            session,
            match_id="demo",
            innings_id=inn2,
            batter_id=aus_batters[0].id,
            bowler_id=ind_batters[-1].id,
            delivery=Delivery(batter_runs=6),
        )
        inn3 = session.scalar(
            text("SELECT id FROM innings WHERE match_id = 'demo' AND innings_number = 3")
        )
        assert inn3 is not None
        # Innings 3: 10 runs all out -> creates innings 4 (target 11)
        for idx, batter in enumerate(ind_batters[:10]):
            record_delivery(
                session,
                match_id="demo",
                innings_id=inn3,
                batter_id=batter.id,
                bowler_id=aus_batters[-1].id,
                delivery=Delivery(
                    batter_runs=6 if idx == 0 else (4 if idx == 1 else 0),
                    wicket=True,
                    wicket_type="bowled",
                ),
                dismissed_player_id=batter.id,
            )
        inn4 = session.scalar(
            text("SELECT id FROM innings WHERE match_id = 'demo' AND innings_number = 4")
        )
        assert inn4 is not None
        # Innings 4: 4 runs (live chase against innings 3's 10 -> target 11)
        record_delivery(
            session,
            match_id="demo",
            innings_id=inn4,
            batter_id=aus_batters[0].id,
            bowler_id=ind_batters[-1].id,
            delivery=Delivery(batter_runs=4),
        )
        session.commit()

        # Latest Ask Match snapshot is bounded to cycle 2 (innings 3 & 4)
        # with innings 4 target computed strictly from innings 3.
        latest = build_match_snapshot(session, "demo")
        assert latest.data["match"]["status"] == "live"
        assert latest.data["match"]["result"] is None
        innings_list = latest.data["innings"]
        assert [inn["innings_number"] for inn in innings_list] == [3, 4]
        assert innings_list[1]["target"] == 11
        assert innings_list[1]["runs_needed"] == 7
        assert innings_list[1]["balls_remaining"] == 119

        # Point-in-time snapshot for commentary on innings 2 still sees cycle 1.
        historical = build_match_snapshot(session, "demo", up_to_seq=win_ball_inn2.seq)
        assert historical.data["match"]["status"] == "live"
        hist_innings = historical.data["innings"]
        assert [inn["innings_number"] for inn in hist_innings] == [1, 2]
        assert hist_innings[1]["target"] == 5
