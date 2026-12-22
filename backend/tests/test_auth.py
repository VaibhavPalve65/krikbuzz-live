from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.api.dependencies import get_db
from app.auth.security import hash_password, verify_password
from app.core import config
from app.core.config import DATABASE_URL
from app.db.base import Base
from app.db.models import User
from app.main import app
from app.services.simulator import bootstrap_demo_match


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
requires_test_database = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="authentication integration tests require TEST_DATABASE_URL",
)


@pytest.fixture(scope="module")
def test_engine():
    if not TEST_DATABASE_URL:
        pytest.skip("authentication integration tests require TEST_DATABASE_URL")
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


@pytest.fixture
def auth_client(test_engine, monkeypatch):
    with test_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE balls, innings, players, predictions, "
                "chat_messages, users, matches RESTART IDENTITY CASCADE"
            )
        )
    monkeypatch.setattr(
        config, "JWT_SECRET_KEY", "test-only-secret-not-production-32"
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


def test_password_hashing_and_verification() -> None:
    password_hash = hash_password("correct horse battery staple")

    assert password_hash != "correct horse battery staple"
    assert password_hash.startswith("scrypt$")
    assert verify_password("correct horse battery staple", password_hash)
    assert not verify_password("wrong password", password_hash)


@pytest.mark.parametrize(
    ("secret_key", "expiry_value"),
    [
        (None, "30"),
        ("too-short", "30"),
        ("test-only-secret-not-production-32", None),
        ("test-only-secret-not-production-32", ""),
        ("test-only-secret-not-production-32", "not-an-integer"),
        ("test-only-secret-not-production-32", "0"),
        ("test-only-secret-not-production-32", "-5"),
    ],
)
def test_invalid_jwt_configuration_is_rejected(
    secret_key: str | None,
    expiry_value: str | None,
) -> None:
    with pytest.raises(RuntimeError):
        config.validate_jwt_configuration(secret_key, expiry_value)


@requires_test_database
def test_signup_returns_safe_fan_user_and_token(auth_client) -> None:
    client, _factory = auth_client
    response = client.post(
        "/api/auth/signup",
        json={
            "email": " Fan@Example.com ",
            "password": "correct horse battery staple",
            "name": "Fan User",
            "role": "admin",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["user"] == {
        "email": "fan@example.com",
        "name": "Fan User",
        "role": "fan",
        "id": body["user"]["id"],
    }
    assert "password" not in body
    assert "password_hash" not in body


@requires_test_database
def test_duplicate_signup_is_rejected(auth_client) -> None:
    client, _factory = auth_client
    payload = {
        "email": "duplicate@example.com",
        "password": "correct horse battery staple",
        "name": "Duplicate",
    }
    assert client.post("/api/auth/signup", json=payload).status_code == 201
    payload["email"] = " DUPLICATE@example.com "
    assert client.post("/api/auth/signup", json=payload).status_code == 409


@requires_test_database
def test_login_success_and_invalid_credentials(auth_client) -> None:
    client, _factory = auth_client
    client.post(
        "/api/auth/signup",
        json={
            "email": "login@example.com",
            "password": "correct horse battery staple",
            "name": "Login User",
        },
    )
    success = client.post(
        "/api/auth/login",
        json={
            "email": " LOGIN@example.com ",
            "password": "correct horse battery staple",
        },
    )
    invalid = client.post(
        "/api/auth/login",
        json={
            "email": "login@example.com",
            "password": "wrong password",
        },
    )

    assert success.status_code == 200
    assert success.json()["user"]["role"] == "fan"
    assert invalid.status_code == 401


@requires_test_database
def test_missing_invalid_and_expired_tokens_are_rejected(auth_client) -> None:
    client, _factory = auth_client
    missing = client.get("/api/auth/me")
    invalid = client.get(
        "/api/auth/me", headers={"Authorization": "Bearer malformed"}
    )
    expired = jwt.encode(
        {
            "sub": "00000000-0000-0000-0000-000000000000",
            "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
        },
        config.JWT_SECRET_KEY,
        algorithm=config.JWT_ALGORITHM,
    )
    expired_response = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {expired}"}
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert expired_response.status_code == 401


@requires_test_database
def test_authenticated_fan_access_and_admin_simulation_authorization(
    auth_client,
) -> None:
    client, factory = auth_client
    fan_signup = client.post(
        "/api/auth/signup",
        json={
            "email": "fan-access@example.com",
            "password": "correct horse battery staple",
            "name": "Fan Access",
        },
    ).json()
    fan_headers = {
        "Authorization": f"Bearer {fan_signup['access_token']}"
    }

    with factory() as session:
        bootstrap_demo_match(session)
        admin = User(
            email="admin@example.com",
            password_hash=hash_password("admin password"),
            name="Admin",
            role="admin",
        )
        session.add(admin)
        session.commit()
        admin_id = str(admin.id)

    fan_me = client.get("/api/auth/me", headers=fan_headers)
    fan_simulation = client.post(
        "/api/matches/demo/simulate", headers=fan_headers
    )
    admin_login = client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "admin password"},
    )
    admin_simulation = client.post(
        "/api/matches/demo/simulate",
        headers={
            "Authorization": f"Bearer {admin_login.json()['access_token']}"
        },
    )

    assert fan_me.status_code == 200
    assert fan_me.json()["role"] == "fan"
    assert fan_simulation.status_code == 403
    assert admin_login.status_code == 200
    assert admin_login.json()["user"]["id"] == admin_id
    assert admin_simulation.status_code == 200


@requires_test_database
def test_forged_admin_role_claim_does_not_authorize_fan(
    auth_client,
) -> None:
    client, factory = auth_client
    fan_signup = client.post(
        "/api/auth/signup",
        json={
            "email": "forged-role@example.com",
            "password": "correct horse battery staple",
            "name": "Forged Role Fan",
        },
    ).json()
    fan_id = fan_signup["user"]["id"]
    forged_token = jwt.encode(
        {
            "sub": fan_id,
            "role": "admin",
            "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        config.JWT_SECRET_KEY,
        algorithm=config.JWT_ALGORITHM,
    )

    with factory() as session:
        bootstrap_demo_match(session)
        persisted_fan = session.get(User, fan_id)
        assert persisted_fan is not None
        assert persisted_fan.role == "fan"

    response = client.post(
        "/api/matches/demo/simulate",
        headers={"Authorization": f"Bearer {forged_token}"},
    )

    assert response.status_code == 403
