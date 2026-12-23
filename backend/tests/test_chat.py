
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import get_db
from app.auth.security import create_access_token, hash_password
from app.core import config
from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import ChatMessage, Match, User
from app.main import app
from app.services import chat_service
from app.services.moderation import (
    ModerationDecision,
    ModerationUnavailableError,
)


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="chat integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("chat tests require TEST_DATABASE_URL")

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
                    "TEST_DATABASE_URL must point to krikbuzz_test"
                )

            existing = set(
                inspect(connection).get_table_names(schema="public")
            )

            if existing & set(Base.metadata.tables):
                pytest.fail(
                    "Test database already contains application tables"
                )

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

    monkeypatch.setattr(
        config,
        "JWT_SECRET_KEY",
        "test-only-secret-not-production-32",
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


def _create_user(
    session: Session,
    email: str,
    role: str = "fan",
) -> User:
    user = User(
        email=email,
        password_hash=hash_password("test-password"),
        name=email.split("@", 1)[0].title(),
        role=role,
    )
    session.add(user)
    session.flush()
    return user


def _seed_match(session: Session, match_id: str = "chat-demo") -> Match:
    match = Match(
        id=match_id,
        name="Chat Demo",
        status="live",
    )
    session.add(match)
    session.flush()
    return match


def _token(user: User) -> str:
    return create_access_token(str(user.id))


def _send(
    client: TestClient,
    token: str,
    text_value: str = "Great shot!",
    match_id: str = "chat-demo",
):
    return client.post(
        f"/api/matches/{match_id}/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": text_value},
    )


def _allow_moderation(monkeypatch, calls=None):
    def approve(message_text):
        if calls is not None:
            calls.append(message_text)
        return ModerationDecision(
            allowed=True,
            reason="Acceptable cricket discussion",
        )

    monkeypatch.setattr(
        chat_service.moderation,
        "moderate_text",
        approve,
    )


def test_chat_fan_authorization_and_approved_persistence(
    context, monkeypatch
):
    client, factory = context
    _allow_moderation(monkeypatch)

    with factory() as session:
        _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        admin = _create_user(session, "admin@example.com", role="admin")
        session.commit()

        fan_token = _token(fan)
        admin_token = _token(admin)

    # Authentication is mandatory.
    assert client.post(
        "/api/matches/chat-demo/chat",
        json={"text": "Great shot!"},
    ).status_code == 401

    # Admins cannot use the fan chat endpoint.
    assert _send(client, admin_token).status_code == 403

    response = _send(client, fan_token)

    assert response.status_code == 201

    body = response.json()
    assert body["match_id"] == "chat-demo"
    assert body["display_name"] == "Fan"
    assert body["text"] == "Great shot!"
    assert "id" in body
    assert "created_at" in body
    assert "password_hash" not in body

    with factory() as session:
        count = session.scalar(
            select(func.count(ChatMessage.id))
        )
        assert count == 1


def test_chat_rejects_abusive_message_without_persisting(
    context, monkeypatch
):
    client, factory = context

    with factory() as session:
        _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(fan)

    monkeypatch.setattr(
        chat_service.moderation,
        "moderate_text",
        lambda _text: ModerationDecision(
            allowed=False,
            reason="Abusive language",
        ),
    )

    response = _send(client, token, "Abusive message")

    assert response.status_code == 422

    with factory() as session:
        count = session.scalar(
            select(func.count(ChatMessage.id))
        )
        assert count == 0


def test_chat_provider_failure_returns_503_without_persisting(
    context, monkeypatch
):
    client, factory = context

    with factory() as session:
        _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(fan)

    def unavailable(_text):
        raise ModerationUnavailableError("Provider unavailable")

    monkeypatch.setattr(
        chat_service.moderation,
        "moderate_text",
        unavailable,
    )

    response = _send(client, token)

    assert response.status_code == 503

    with factory() as session:
        count = session.scalar(
            select(func.count(ChatMessage.id))
        )
        assert count == 0


def test_chat_rate_limit_rejects_sixth_message_before_moderation(
    context, monkeypatch
):
    client, factory = context
    moderation_calls = []
    _allow_moderation(monkeypatch, moderation_calls)

    with factory() as session:
        _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(fan)

    for _ in range(5):
        response = _send(client, token)
        assert response.status_code == 201

    sixth = _send(client, token)

    assert sixth.status_code == 429
    assert len(moderation_calls) == 5

    with factory() as session:
        count = session.scalar(
            select(func.count(ChatMessage.id))
        )
        assert count == 5


def test_chat_rate_limits_are_independent_per_user(
    context, monkeypatch
):
    client, factory = context
    _allow_moderation(monkeypatch)

    with factory() as session:
        _seed_match(session)
        first = _create_user(session, "first@example.com")
        second = _create_user(session, "second@example.com")
        session.commit()

        first_token = _token(first)
        second_token = _token(second)

    for _ in range(5):
        assert _send(client, first_token).status_code == 201

    assert _send(client, first_token).status_code == 429

    # The second fan has an independent rate limit.
    assert _send(client, second_token).status_code == 201


def test_chat_history_is_scoped_to_requested_match(
    context, monkeypatch
):
    client, factory = context
    _allow_moderation(monkeypatch)

    with factory() as session:
        _seed_match(session, "chat-demo")
        _seed_match(session, "other-match")
        fan = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(fan)

    assert _send(client, token, "First match message").status_code == 201

    assert _send(
        client,
        token,
        "Second match message",
        match_id="other-match",
    ).status_code == 201

    response = client.get("/api/matches/chat-demo/chat")

    assert response.status_code == 200

    messages = response.json()["messages"]

    assert len(messages) == 1
    assert messages[0]["match_id"] == "chat-demo"
    assert messages[0]["text"] == "First match message"


def test_chat_rejects_blank_and_oversized_messages(
    context, monkeypatch
):
    client, factory = context
    moderation_calls = []
    _allow_moderation(monkeypatch, moderation_calls)

    with factory() as session:
        _seed_match(session)
        fan = _create_user(session, "fan@example.com")
        session.commit()
        token = _token(fan)

    assert _send(client, token, "   ").status_code == 422
    assert _send(client, token, "x" * 4001).status_code == 422

    # Invalid messages must not consume AI moderation requests.
    assert moderation_calls == []
