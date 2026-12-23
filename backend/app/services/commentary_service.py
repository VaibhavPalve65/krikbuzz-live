from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from google import genai
from google.genai import types
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, joinedload

from app.core import config
from app.db.models import Ball, BallCommentary
from app.realtime.events import publish_commentary_notification
from app.services.match_context import MatchSnapshot, build_match_snapshot


REQUEST_TIMEOUT_MS = 20_000
MAX_COMMENTARY_LENGTH = 500
MAX_ATTEMPTS = 5
LEASE_SECONDS = 60
MAX_BACKOFF_SECONDS = 60
MAX_ERROR_LENGTH = 450

COMMENTARY_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
    },
    "required": ["text"],
}


class CommentaryGenerationError(RuntimeError):
    """Raised when the AI commentary provider fails or returns invalid output."""


@dataclass(frozen=True)
class ClaimedCommentaryJob:
    id: int
    match_id: str
    ball_id: int
    seq: int
    attempts: int
    lease_token: uuid.UUID


@dataclass(frozen=True)
class GeneratedCommentary:
    text: str
    model: str


def enqueue_ball_commentary(session: Session, ball: Ball) -> BallCommentary:
    """Create a pending commentary job for a newly flushed ball.

    Called inside the scoring transaction so pending jobs commit and roll back
    atomically with their delivery without ever calling Gemini inline.
    """
    commentary = BallCommentary(
        match_id=ball.match_id,
        ball_id=ball.id,
        seq=ball.seq,
        status="pending",
        attempts=0,
    )
    session.add(commentary)
    session.flush()
    return commentary


def backfill_missing_commentary(session: Session, *, limit: int = 100) -> int:
    """Ensure persisted balls created outside record_delivery have a job row."""
    missing = session.execute(
        select(Ball.match_id, Ball.id, Ball.seq)
        .outerjoin(BallCommentary, BallCommentary.ball_id == Ball.id)
        .where(BallCommentary.id.is_(None))
        .order_by(Ball.id)
        .limit(limit)
    ).all()
    if not missing:
        return 0

    rows = [
        {
            "match_id": row.match_id,
            "ball_id": row.id,
            "seq": row.seq,
            "status": "pending",
            "attempts": 0,
        }
        for row in missing
    ]
    if session.get_bind().dialect.name == "postgresql":
        result = session.execute(
            pg_insert(BallCommentary)
            .values(rows)
            .on_conflict_do_nothing(index_elements=[BallCommentary.ball_id])
            .returning(BallCommentary.id)
        )
        return len(result.scalars().all())

    created = 0
    for row in rows:
        session.add(BallCommentary(**row))
        created += 1
    session.flush()
    return created


def claim_next_commentary_job(
    session: Session,
    *,
    now: datetime | None = None,
    lease_seconds: int = LEASE_SECONDS,
    max_attempts: int = MAX_ATTEMPTS,
) -> ClaimedCommentaryJob | None:
    """Claim one due pending job or expired processing lease using SKIP LOCKED.

    Each claim counts as one attempt so repeated worker crashes across expired
    leases still terminate cleanly at ``max_attempts``.
    """
    if now is not None:
        current_time = now
    elif session.get_bind().dialect.name == "postgresql":
        current_time = session.execute(
            select(func.clock_timestamp())
        ).scalar_one()
    else:
        current_time = datetime.now(timezone.utc)
    lease_cutoff = current_time - timedelta(seconds=lease_seconds)

    # Finalize expired processing leases that have already exhausted attempts.
    session.execute(
        update(BallCommentary)
        .where(
            BallCommentary.status == "processing",
            or_(
                BallCommentary.locked_at.is_(None),
                BallCommentary.locked_at <= lease_cutoff,
            ),
            BallCommentary.attempts >= max_attempts,
        )
        .values(
            status="failed",
            locked_at=None,
            lease_token=None,
            last_error="max attempts exceeded after worker lease expired",
            updated_at=current_time,
        )
    )

    statement = (
        select(BallCommentary)
        .where(
            BallCommentary.attempts < max_attempts,
            or_(
                (BallCommentary.status == "pending")
                & (BallCommentary.next_attempt_at <= current_time),
                (BallCommentary.status == "processing")
                & (
                    BallCommentary.locked_at.is_(None)
                    | (BallCommentary.locked_at <= lease_cutoff)
                ),
            ),
        )
        .order_by(
            BallCommentary.next_attempt_at.asc(),
            BallCommentary.seq.asc(),
            BallCommentary.id.asc(),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = session.scalar(statement)
    if job is None:
        return None

    lease_token = uuid.uuid4()
    job.attempts = job.attempts + 1
    job.status = "processing"
    job.locked_at = current_time
    job.lease_token = lease_token
    job.updated_at = current_time
    session.flush()
    return ClaimedCommentaryJob(
        id=job.id,
        match_id=job.match_id,
        ball_id=job.ball_id,
        seq=job.seq,
        attempts=job.attempts,
        lease_token=lease_token,
    )


def _allocate_publish_seq(session: Session, match_id: str) -> int:
    """Allocate the next commit-ordered publish_seq for a match.

    The upsert acquires an exclusive row lock on match_commentary_cursors for
    this match_id and holds it until COMMIT or ROLLBACK, guaranteeing that
    concurrent completions become visible strictly in publish_seq order.
    """
    return int(
        session.execute(
            text(
                "INSERT INTO match_commentary_cursors (match_id, last_publish_seq) "
                "VALUES (:match_id, 1) "
                "ON CONFLICT (match_id) DO UPDATE "
                "SET last_publish_seq = match_commentary_cursors.last_publish_seq + 1 "
                "RETURNING last_publish_seq"
            ),
            {"match_id": match_id},
        ).scalar_one()
    )


def _lock_claimed_job(
    session: Session, job: ClaimedCommentaryJob
) -> BallCommentary | None:
    row = session.scalar(
        select(BallCommentary)
        .options(joinedload(BallCommentary.ball))
        .where(
            BallCommentary.id == job.id,
            BallCommentary.status == "processing",
            BallCommentary.lease_token == job.lease_token,
        )
        .with_for_update(of=BallCommentary)
    )
    return row


def complete_commentary_job(
    session: Session,
    job: ClaimedCommentaryJob,
    generated: GeneratedCommentary,
    *,
    now: datetime | None = None,
) -> BallCommentary | None:
    """Persist completed commentary with a commit-ordered publish_seq and notify.

    Returns None if the worker's lease was lost/reclaimed before completion.
    """
    row = _lock_claimed_job(session, job)
    if row is None:
        return None

    completed_at = now or datetime.now(timezone.utc)
    publish_seq = _allocate_publish_seq(session, row.match_id)

    row.status = "completed"
    row.text = generated.text.strip()[:MAX_COMMENTARY_LENGTH]
    row.model = generated.model[:128]
    row.publish_seq = publish_seq
    row.locked_at = None
    row.lease_token = None
    row.last_error = None
    row.completed_at = completed_at
    row.updated_at = completed_at
    session.flush()
    publish_commentary_notification(session, row)
    return row


def _sanitize_error(error_message: str) -> str:
    compact = " ".join(error_message.split())
    if config.GEMINI_API_KEY:
        compact = compact.replace(config.GEMINI_API_KEY, "[redacted]")
    return compact[:MAX_ERROR_LENGTH] or "commentary generation failed"


def compute_retry_delay_seconds(attempts: int) -> int:
    return min(MAX_BACKOFF_SECONDS, 2 ** max(1, attempts))


def fail_commentary_job(
    session: Session,
    job: ClaimedCommentaryJob,
    error_message: str,
    *,
    max_attempts: int = MAX_ATTEMPTS,
    now: datetime | None = None,
) -> BallCommentary | None:
    """Record a failed attempt with bounded exponential backoff or mark failed.

    Returns None if the worker's lease was lost/reclaimed.
    """
    row = _lock_claimed_job(session, job)
    if row is None:
        return None

    current_time = now or datetime.now(timezone.utc)
    row.locked_at = None
    row.lease_token = None
    row.last_error = _sanitize_error(error_message)
    row.updated_at = current_time

    if row.attempts >= max_attempts:
        row.status = "failed"
    else:
        row.status = "pending"
        row.next_attempt_at = current_time + timedelta(
            seconds=compute_retry_delay_seconds(row.attempts)
        )
    session.flush()
    return row


def build_ball_commentary_payload(
    snapshot: MatchSnapshot, target_seq: int
) -> dict[str, object]:
    """Extract compact, strictly point-in-time context for one delivery."""
    balls = snapshot.data["balls"]
    assert isinstance(balls, list)
    target_ball = next(
        (ball for ball in balls if isinstance(ball, dict) and ball["seq"] == target_seq),
        None,
    )
    if target_ball is None:
        raise CommentaryGenerationError(
            f"ball seq {target_seq} not found in match snapshot"
        )

    innings_number = target_ball["innings_number"]
    innings_list = snapshot.data["innings"]
    assert isinstance(innings_list, list)
    current_innings = next(
        (
            inn
            for inn in innings_list
            if isinstance(inn, dict) and inn["innings_number"] == innings_number
        ),
        None,
    )
    recent_balls = [
        ball
        for ball in balls
        if isinstance(ball, dict) and ball["innings_number"] == innings_number
    ][-6:]

    batter_name = target_ball["batter"]
    bowler_name = target_ball["bowler"]
    batting_stats = snapshot.data["batting_stats"]
    bowling_stats = snapshot.data["bowling_stats"]
    assert isinstance(batting_stats, list)
    assert isinstance(bowling_stats, list)
    batter_stat = next(
        (
            entry
            for entry in batting_stats
            if isinstance(entry, dict)
            and entry["innings_number"] == innings_number
            and entry["name"] == batter_name
        ),
        None,
    )
    bowler_stat = next(
        (
            entry
            for entry in bowling_stats
            if isinstance(entry, dict)
            and entry["innings_number"] == innings_number
            and entry["name"] == bowler_name
        ),
        None,
    )

    return {
        "match": snapshot.data["match"],
        "innings": current_innings,
        "target_ball": target_ball,
        "batter_stat": batter_stat,
        "bowler_stat": bowler_stat,
        "recent_balls": recent_balls,
    }


def generate_commentary_text(
    payload: dict[str, object],
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> GeneratedCommentary:
    """Generate concise, strictly grounded commentary for one delivery via Gemini."""
    key = api_key if api_key is not None else config.GEMINI_API_KEY
    chosen_model = model or config.GEMINI_MODEL
    if not key:
        raise CommentaryGenerationError("AI commentary provider is not configured")

    try:
        with genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        ) as client:
            response = client.models.generate_content(
                model=chosen_model,
                contents=(
                    "Write one concise, vivid ball-by-ball cricket commentary line "
                    "(1-2 sentences, max 500 characters) for `target_ball` using ONLY "
                    "the facts in <match_data>. Do NOT invent venue, weather, pitch "
                    "conditions, shot direction/type, fielding positions, crowd reaction, "
                    "or career statistics.\n\n"
                    f"<match_data>{json.dumps(payload, separators=(',', ':'))}</match_data>"
                ),
                config=types.GenerateContentConfig(
                    system_instruction=(
                        "You are a factual cricket commentator. Describe only the "
                        "supplied delivery and exact score state. Return JSON with "
                        "a single non-empty string field `text`."
                    ),
                    response_mime_type="application/json",
                    response_json_schema=COMMENTARY_SCHEMA,
                    temperature=0,
                    max_output_tokens=200,
                ),
            )

        if not response.text:
            raise ValueError("empty commentary response")
        parsed = json.loads(response.text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("text"), str):
            raise ValueError("invalid commentary response schema")
        text_value = parsed["text"].strip()
        if not text_value:
            raise ValueError("blank commentary text")
        if len(text_value) > MAX_COMMENTARY_LENGTH:
            text_value = text_value[:MAX_COMMENTARY_LENGTH].rstrip()
        return GeneratedCommentary(text=text_value, model=chosen_model)
    except CommentaryGenerationError:
        raise
    except Exception as error:
        raise CommentaryGenerationError(
            "AI commentary provider unavailable"
        ) from error


def process_one_commentary_job(
    session_factory,
    *,
    generator=None,
    backfill: bool = False,
) -> bool:
    """Backfill (optionally), claim, generate outside DB locks, and commit result."""
    active_generator = generator if generator is not None else generate_commentary_text
    if backfill:
        with session_factory() as session:
            backfill_missing_commentary(session)
            session.commit()

    with session_factory() as session:
        job = claim_next_commentary_job(session)
        session.commit()
    if job is None:
        return False

    try:
        with session_factory() as session:
            snapshot = build_match_snapshot(
                session, job.match_id, up_to_seq=job.seq
            )
        payload = build_ball_commentary_payload(snapshot, job.seq)
        generated = active_generator(payload)
    except Exception as error:
        with session_factory() as session:
            fail_commentary_job(session, job, str(error))
            session.commit()
        return True

    with session_factory() as session:
        complete_commentary_job(session, job, generated)
        session.commit()
    return True


def list_completed_commentary(
    session: Session,
    *,
    match_id: str,
    since: int = 0,
    limit: int = 50,
) -> list[BallCommentary]:
    bounded_limit = max(1, min(limit, 200))
    return list(
        session.scalars(
            select(BallCommentary)
            .options(joinedload(BallCommentary.ball))
            .where(
                BallCommentary.match_id == match_id,
                BallCommentary.status == "completed",
                BallCommentary.seq > since,
            )
            .order_by(BallCommentary.seq.asc())
            .limit(bounded_limit)
        ).all()
    )


def get_ball_commentary(
    session: Session, *, match_id: str, seq: int
) -> BallCommentary | None:
    return session.scalar(
        select(BallCommentary)
        .options(joinedload(BallCommentary.ball))
        .where(
            BallCommentary.match_id == match_id,
            BallCommentary.seq == seq,
        )
    )
