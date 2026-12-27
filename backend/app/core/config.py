import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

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


def normalize_origin(raw_origin: str) -> str | None:
    """Validate and normalize one http(s) origin, or return None if invalid."""
    origin = raw_origin.strip()
    if not origin or origin == "*":
        return None
    if (
        "?" in origin
        or "#" in origin
        or "," in origin
        or "*" in origin
        or "\\" in origin
        or "%" in origin
    ):
        return None
    if any(ch.isspace() for ch in origin):
        return None

    try:
        parts = urlsplit(origin)
    except ValueError:
        return None

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if (
        not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.netloc.endswith(":")
    ):
        return None
    if parts.path not in ("", "/"):
        return None
    if parts.query or parts.fragment:
        return None

    try:
        port = parts.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None

    hostname = parts.hostname.lower()
    if ":" in hostname:
        try:
            ipaddress.IPv6Address(hostname)
        except ValueError:
            return None
        hostname = f"[{hostname}]"

    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{hostname}"
    return f"{scheme}://{hostname}:{port}"


def parse_cors_origins(raw_value: str | None) -> tuple[str, ...]:
    """Parse explicit comma-separated browser origins for CORS and WebSockets."""
    if not raw_value or not raw_value.strip():
        return ()

    origins: list[str] = []
    seen: set[str] = set()
    for entry in raw_value.split(","):
        candidate = entry.strip()
        if not candidate:
            continue
        if candidate == "*":
            raise RuntimeError(
                "CORS_ORIGINS must list explicit origins and cannot contain '*'"
            )
        normalized = normalize_origin(candidate)
        if normalized is None:
            raise RuntimeError(
                "CORS_ORIGINS entries must be valid http(s) origins without "
                "userinfo, paths, queries, fragments, or malformed ports"
            )
        if normalized not in seen:
            seen.add(normalized)
            origins.append(normalized)
    return tuple(origins)


CORS_ORIGINS: tuple[str, ...] = parse_cors_origins(os.getenv("CORS_ORIGINS"))


def parse_bool_flag(raw_value: str | None) -> bool:
    """Return True only when an environment flag is explicitly 'true'."""
    if raw_value is None:
        return False
    return raw_value.strip().lower() == "true"


RUN_EMBEDDED_WORKERS: bool = parse_bool_flag(os.getenv("RUN_EMBEDDED_WORKERS"))


JWT_SECRET_KEY, JWT_ACCESS_TOKEN_EXPIRE_MINUTES = validate_jwt_configuration(
    os.getenv("JWT_SECRET_KEY"),
    os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES"),
)
