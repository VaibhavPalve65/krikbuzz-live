import os
from pathlib import Path

from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(ENV_FILE)

DATABASE_URL = os.getenv("DATABASE_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
JWT_ALGORITHM = "HS256"


def validate_jwt_configuration(
    secret_key: str | None,
    expiry_value: str | None,
) -> tuple[str, int]:
    """Validate required JWT settings without exposing secret values."""
    if not secret_key:
        raise RuntimeError("JWT_SECRET_KEY must be configured")
    if len(secret_key.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be at least 32 bytes long")

    if expiry_value is None or not expiry_value.strip():
        raise RuntimeError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer"
        )
    try:
        expiry_minutes = int(expiry_value)
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer"
        ) from error
    if expiry_minutes <= 0:
        raise RuntimeError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer"
        )
    return secret_key, expiry_minutes


JWT_SECRET_KEY, JWT_ACCESS_TOKEN_EXPIRE_MINUTES = validate_jwt_configuration(
    os.getenv("JWT_SECRET_KEY"),
    os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES"),
)
