from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app.api.dependencies import get_db
from app.core import config
from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import (
    Ball,
    BallCommentary,
    Innings,
    Match,
    MatchCommentaryCursor,
    Player,
)
from app.domain.cricket import Delivery
from app.main import app
from app.realtime.events import COMMENTARY_NOTIFICATION_CHANNEL
from app.realtime.listener import _psycopg_url
from app.services import commentary_service
from app.services.commentary_service import (
    CommentaryGenerationError,
    GeneratedCommentary,
    MAX_ATTEMPTS,
    backfill_missing_commentary,
    claim_next_commentary_job,
    complete_commentary_job,
    fail_commentary_job,
    generate_commentary_text,
    process_one_commentary_job,
)
from app.services.delivery_service import record_delivery


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="commentary integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("commentary tests require TEST_DATABASE_URL")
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
def context(test_engine):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE match_questions, ball_commentary, "
                "match_commentary_cursors, predictions, balls, innings, "
                "players, chat_messages, users, matches "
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
            yield client, factory
    finally:
        app.dependency_overrides.clear()


def _seed_balls(session, count: int = 1, match_id: str = "comm-demo"):
    match = Match(id=match_id, name="Commentary Demo", status="live")
    inn = Innings(
        match=match,
        innings_number=1,
        batting_team="India",
        bowling_team="Australia",
        status="live",
    )
    batter = Player(match=match, name="Rohit Sharma", team_name="India", role="batter")
    bowler = Player(match=match, name="Pat Cummins", team_name="Australia", role="bowler")
    session.add(match)
    session.flush()
    balls = []
    for i in range(count):
        balls.append(
            record_delivery(
                session,
                match_id=match.id,
                innings_id=inn.id,
                batter_id=batter.id,
                bowler_id=bowler.id,
                delivery=Delivery(batter_runs=i % 5),
            )
        )
    return match, inn, batter, bowler, balls


def test_generate_commentary_validates_schema_and_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    with pytest.raises(CommentaryGenerationError):
        generate_commentary_text({"target_ball": {"seq": 1}})

    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(config, "GEMINI_MODEL", "custom-model")

    class FakeModels:
        def __init__(self, text_value):
            self.text_value = text_value
            self.last_model = None

        def generate_content(self, *, model, contents, config):
            self.last_model = model
            return SimpleNamespace(text=self.text_value)

    class FakeClient:
        def __init__(self, text_value):
            self.models = FakeModels(text_value)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    fake_ok = FakeClient(json.dumps({"text": "  Four runs off the bat.  "}))
    monkeypatch.setattr(
        commentary_service.genai,
        "Client",
        lambda **_kwargs: fake_ok,
    )
    result = generate_commentary_text({"target_ball": {"seq": 1}})
    assert result.text == "Four runs off the bat."
    assert result.model == "custom-model"
    assert fake_ok.models.last_model == "custom-model"

    fake_bad = FakeClient(json.dumps({"wrong": "field"}))
    monkeypatch.setattr(
        commentary_service.genai,
        "Client",
        lambda **_kwargs: fake_bad,
    )
    with pytest.raises(CommentaryGenerationError):
        generate_commentary_text({"target_ball": {"seq": 1}})

    fake_blank = FakeClient(json.dumps({"text": "   "}))
    monkeypatch.setattr(
        commentary_service.genai,
        "Client",
        lambda **_kwargs: fake_blank,
    )
    with pytest.raises(CommentaryGenerationError):
        generate_commentary_text({"target_ball": {"seq": 1}})


@requires_test_database
def test_delivery_enqueues_pending_commentary_atomically(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=1, match_id="rollback-demo")
        session.rollback()

    with factory() as session:
        assert session.scalar(select(func.count(Ball.id))) == 0
        assert session.scalar(select(func.count(BallCommentary.id))) == 0

    with factory() as session:
        match, _inn, _b, _bw, balls = _seed_balls(session, count=1)
        session.commit()

        row = session.scalar(
            select(BallCommentary).where(BallCommentary.ball_id == balls[0].id)
        )
        assert row is not None
        assert row.match_id == match.id
        assert row.seq == 1
        assert row.status == "pending"
        assert row.publish_seq is None


@requires_test_database
def test_skip_locked_prevents_duplicate_claims(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=2)
        session.commit()

    claimed_ids: list[int] = []
    barrier = threading.Barrier(2)

    def worker():
        with factory() as session:
            barrier.wait(timeout=5.0)
            job = claim_next_commentary_job(session)
            session.commit()
            if job is not None:
                claimed_ids.append(job.id)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(claimed_ids) == 2
    assert len(set(claimed_ids)) == 2


@requires_test_database
def test_commit_order_safe_publish_seq_handles_out_of_order_completion(context):
    _client, factory = context
    with factory() as session:
        match, _inn, _b, _bw, _balls = _seed_balls(session, count=2)
        session.commit()
        match_id = match.id

    with factory() as session:
        job1 = claim_next_commentary_job(session)
        job2 = claim_next_commentary_job(session)
        session.commit()
    assert job1 is not None and job2 is not None
    assert job1.seq == 1 and job2.seq == 2

    # Finish ball 2 BEFORE ball 1.
    with factory() as session:
        completed2 = complete_commentary_job(
            session, job2, GeneratedCommentary(text="Second ball", model="m")
        )
        session.commit()
    assert completed2 is not None
    assert completed2.publish_seq == 1

    with factory() as session:
        completed1 = complete_commentary_job(
            session, job1, GeneratedCommentary(text="First ball", model="m")
        )
        session.commit()
    assert completed1 is not None
    assert completed1.publish_seq == 2

    with factory() as session:
        cursor = session.get(MatchCommentaryCursor, match_id)
        assert cursor is not None
        assert cursor.last_publish_seq == 2


@requires_test_database
def test_stale_lease_cannot_complete_or_bump_publish_seq(context):
    _client, factory = context
    with factory() as session:
        match, _inn, _b, _bw, _balls = _seed_balls(session, count=1)
        session.commit()
        match_id = match.id
        t0 = session.execute(select(func.clock_timestamp())).scalar_one()

    # Worker A claims at t0
    with factory() as session:
        job_a = claim_next_commentary_job(session, now=t0, lease_seconds=10)
        session.commit()
    assert job_a is not None

    # Worker B reclaims after lease expires at t0 + 20s
    with factory() as session:
        job_b = claim_next_commentary_job(
            session, now=t0 + timedelta(seconds=20), lease_seconds=10
        )
        session.commit()
    assert job_b is not None
    assert job_b.id == job_a.id
    assert job_b.lease_token != job_a.lease_token

    # Stale Worker A tries to complete -> rejected cleanly
    with factory() as session:
        stale_result = complete_commentary_job(
            session, job_a, GeneratedCommentary(text="Stale", model="m")
        )
        session.commit()
    assert stale_result is None

    with factory() as session:
        assert session.get(MatchCommentaryCursor, match_id) is None

    # Valid Worker B completes -> publish_seq = 1
    with factory() as session:
        valid_result = complete_commentary_job(
            session, job_b, GeneratedCommentary(text="Fresh", model="m")
        )
        session.commit()
    assert valid_result is not None
    assert valid_result.publish_seq == 1
    assert valid_result.text == "Fresh"


@requires_test_database
def test_concurrent_completions_commit_strictly_in_publish_seq_order(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=2)
        session.commit()

    with factory() as session:
        job1 = claim_next_commentary_job(session)
        job2 = claim_next_commentary_job(session)
        session.commit()
    assert job1 is not None and job2 is not None

    events: list[str] = []
    tx1_allocated = threading.Event()
    tx2_started = threading.Event()

    def run_tx1():
        with factory() as session:
            row = complete_commentary_job(
                session, job1, GeneratedCommentary(text="Ball 1", model="m")
            )
            assert row is not None and row.publish_seq == 1
            tx1_allocated.set()
            tx2_started.wait(timeout=3.0)
            time.sleep(0.25)
            events.append("tx1_commit")
            session.commit()

    def run_tx2():
        tx1_allocated.wait(timeout=3.0)
        tx2_started.set()
        with factory() as session:
            row = complete_commentary_job(
                session, job2, GeneratedCommentary(text="Ball 2", model="m")
            )
            assert row is not None and row.publish_seq == 2
            events.append("tx2_commit")
            session.commit()

    t1 = threading.Thread(target=run_tx1)
    t2 = threading.Thread(target=run_tx2)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    # tx2 MUST block on match_commentary_cursors until tx1 commits.
    assert events == ["tx1_commit", "tx2_commit"]


@requires_test_database
def test_retry_backoff_and_terminal_failure(context):
    _client, factory = context
    base = datetime.now(timezone.utc)
    with factory() as session:
        _seed_balls(session, count=1)
        session.commit()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        with factory() as session:
            job = claim_next_commentary_job(session, now=base + timedelta(hours=attempt))
            session.commit()
        assert job is not None
        with factory() as session:
            row = fail_commentary_job(
                session,
                job,
                f"provider error {attempt}",
                now=base + timedelta(hours=attempt),
            )
            session.commit()
        assert row is not None
        assert row.attempts == attempt
        if attempt < MAX_ATTEMPTS:
            assert row.status == "pending"
            assert row.next_attempt_at > base + timedelta(hours=attempt)
        else:
            assert row.status == "failed"

    with factory() as session:
        assert (
            claim_next_commentary_job(session, now=base + timedelta(days=1)) is None
        )


@requires_test_database
def test_repeated_lease_expiry_marks_job_failed_at_max_attempts(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=1)
        session.commit()
        base = session.execute(select(func.clock_timestamp())).scalar_one()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        claim_time = base + timedelta(minutes=attempt * 5)
        with factory() as session:
            # Simulate worker crash: claim without ever calling fail/complete.
            job = claim_next_commentary_job(
                session, now=claim_time, lease_seconds=30
            )
            session.commit()
        assert job is not None
        assert job.attempts == attempt

    # After the final lease expires, claiming reaps it as failed and returns None.
    with factory() as session:
        assert (
            claim_next_commentary_job(
                session,
                now=base + timedelta(minutes=(MAX_ATTEMPTS + 1) * 5),
                lease_seconds=30,
            )
            is None
        )
        session.commit()

    with factory() as session:
        row = session.scalar(select(BallCommentary))
        assert row is not None
        assert row.status == "failed"
        assert row.attempts == MAX_ATTEMPTS
        assert row.locked_at is None
        assert row.lease_token is None


@requires_test_database
def test_claim_and_complete_or_fail_do_not_double_increment_attempts(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=2)
        session.commit()

    with factory() as session:
        job1 = claim_next_commentary_job(session)
        job2 = claim_next_commentary_job(session)
        session.commit()
    assert job1 is not None and job1.attempts == 1
    assert job2 is not None and job2.attempts == 1

    with factory() as session:
        completed = complete_commentary_job(
            session, job1, GeneratedCommentary(text="Done", model="m")
        )
        failed = fail_commentary_job(session, job2, "temporary error")
        session.commit()
    assert completed is not None and completed.attempts == 1
    assert failed is not None and failed.attempts == 1


@requires_test_database
def test_backfill_creates_missing_rows_idempotently(context):
    _client, factory = context
    with factory() as session:
        match, inn, batter, bowler, _balls = _seed_balls(session, count=0)
        raw_ball = Ball(
            match_id=match.id,
            innings_id=inn.id,
            batter_id=batter.id,
            bowler_id=bowler.id,
            seq=1,
            over_number=0,
            delivery_number=1,
            batter_runs=1,
            extra_runs=0,
            total_runs=1,
            is_legal=True,
        )
        session.add(raw_ball)
        session.commit()

    with factory() as session:
        assert backfill_missing_commentary(session) == 1
        session.commit()
    with factory() as session:
        assert backfill_missing_commentary(session) == 0
        session.commit()


@requires_test_database
def test_commentary_notification_fires_only_after_commit(context):
    _client, factory = context
    with factory() as session:
        _seed_balls(session, count=1)
        session.commit()

    with psycopg.connect(_psycopg_url(TEST_DATABASE_URL), autocommit=True) as listener:
        listener.execute(f"LISTEN {COMMENTARY_NOTIFICATION_CHANNEL}")

        # Rollback emits no notification
        with factory() as session:
            job = claim_next_commentary_job(session)
            session.commit()
        assert job is not None

        with factory() as session:
            complete_commentary_job(
                session, job, GeneratedCommentary(text="Rolled back", model="m")
            )
            assert next(listener.notifies(timeout=0.2), None) is None
            session.rollback()

        assert next(listener.notifies(timeout=0.2), None) is None

        # Commit emits notification with publish_seq
        with factory() as session:
            completed = complete_commentary_job(
                session, job, GeneratedCommentary(text="Committed", model="m")
            )
            session.commit()
        assert completed is not None
        notification = next(listener.notifies(timeout=3.0))
        payload = json.loads(notification.payload)
        assert payload == {
            "commentary_id": completed.id,
            "match_id": "comm-demo",
            "seq": 1,
            "publish_seq": 1,
        }


@requires_test_database
def test_commentary_rest_endpoints(context):
    client, factory = context
    with factory() as session:
        _seed_balls(session, count=2)
        session.commit()

    assert client.get("/api/matches/unknown/commentary").status_code == 404
    assert client.get("/api/matches/comm-demo/commentary/99").status_code == 404

    # Ball 1 initially pending -> hidden from completed list, visible on item GET
    pending_list = client.get("/api/matches/comm-demo/commentary")
    assert pending_list.status_code == 200
    assert pending_list.json()["commentary"] == []

    item1 = client.get("/api/matches/comm-demo/commentary/1")
    assert item1.status_code == 200
    assert item1.json()["status"] == "pending"

    # Process both jobs using mocked generator
    captured_payloads = []

    def fake_gen(payload):
        captured_payloads.append(payload)
        return GeneratedCommentary(
            text=f"Ball {payload['target_ball']['seq']} delivered.",
            model="test-model",
        )

    assert process_one_commentary_job(factory, generator=fake_gen) is True
    assert process_one_commentary_job(factory, generator=fake_gen) is True
    assert process_one_commentary_job(factory, generator=fake_gen) is False

    # First job only saw seq 1 (no future ball leakage)
    assert len(captured_payloads[0]["recent_balls"]) == 1
    assert captured_payloads[0]["target_ball"]["seq"] == 1

    completed_list = client.get("/api/matches/comm-demo/commentary?since=0&limit=10")
    assert completed_list.status_code == 200
    items = completed_list.json()["commentary"]
    assert [item["seq"] for item in items] == [1, 2]
    assert all(item["status"] == "completed" for item in items)

    filtered = client.get("/api/matches/comm-demo/commentary?since=1")
    assert [item["seq"] for item in filtered.json()["commentary"]] == [2]
