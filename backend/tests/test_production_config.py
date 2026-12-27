from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.core.config import normalize_origin, parse_cors_origins
from app.main import app
from app.realtime.hub import DeliverySubscription, get_realtime_hub


def test_parse_cors_origins_normalizes_and_validates() -> None:
    assert parse_cors_origins(None) == ()
    assert parse_cors_origins("   ") == ()
    assert parse_cors_origins(
        "https://App.Example.com:443/, http://localhost:5173/, https://krikbuzz.netlify.app/"
    ) == (
        "https://app.example.com",
        "http://localhost:5173",
        "https://krikbuzz.netlify.app",
    )
    assert parse_cors_origins(
        "https://app.example.com,https://app.example.com:443/"
    ) == ("https://app.example.com",)
    assert normalize_origin("http://example.com:80/") == "http://example.com"
    assert normalize_origin("https://example.com:8443") == "https://example.com:8443"
    assert normalize_origin("https://[::1]:5173") == "https://[::1]:5173"
    assert normalize_origin("https://[2001:db8::1]:443") == "https://[2001:db8::1]"

    for bad in (
        "",
        "*",
        "https://app.example.com,*",
        "ftp://app.example.com",
        "app.example.com",
        "https://allowed.example.com/path",
        "https://allowed.example.com?x=1",
        "https://allowed.example.com?",
        "https://allowed.example.com#frag",
        "https://allowed.example.com#",
        "https://user@allowed.example.com",
        "https://user:pass@allowed.example.com",
        "https://allowed.example.com:abc",
        "https://allowed.example.com:99999",
        "https://allowed.example.com:0",
        "https://allowed.example.com:",
        "https://[::1",
        "https://[gg::1]",
        r"https://allowed.example.com\evil",
        "https://allowed.example.com%2fevil.com",
    ):
        assert normalize_origin(bad) is None
        if bad != "":
            with pytest.raises(RuntimeError):
                parse_cors_origins(bad)


def test_cors_middleware_allows_only_configured_explicit_origins() -> None:
    env = dict(os.environ)
    env["CORS_ORIGINS"] = "https://app.example.com,https://admin.example.com"
    env["JWT_SECRET_KEY"] = "test-only-secret-not-production-32"
    env["JWT_ACCESS_TOKEN_EXPIRE_MINUTES"] = "30"
    script = (
        "from fastapi.testclient import TestClient; "
        "from app.main import app; "
        "c = TestClient(app); "
        "ok = c.options('/api/health', headers={'Origin':'https://app.example.com','Access-Control-Request-Method':'GET'}); "
        "assert ok.headers.get('access-control-allow-origin') == 'https://app.example.com', ok.headers; "
        "assert ok.headers.get('access-control-allow-credentials') == 'true'; "
        "bad = c.options('/api/health', headers={'Origin':'https://evil.example.com','Access-Control-Request-Method':'GET'}); "
        "assert bad.headers.get('access-control-allow-origin') is None, bad.headers; "
        "get_ok = c.get('/api/health', headers={'Origin':'https://admin.example.com'}); "
        "assert get_ok.status_code == 200; "
        "assert get_ok.headers.get('access-control-allow-origin') == 'https://admin.example.com'; "
        "print('CORS_CHECK_OK')"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CORS_CHECK_OK" in result.stdout


class _MinimalHub:
    def match_exists(self, match_id: str) -> bool:
        return match_id == "demo"

    def load_ball_page(self, _match_id: str, _since: int, _limit: int = 256):
        return []

    def subscribe(self, match_id: str, since: int, loop):
        sub = DeliverySubscription(match_id=match_id, loop=loop, last_queued_seq=since)
        sub.last_sent_seq = since
        return sub

    def unsubscribe(self, subscription: DeliverySubscription) -> None:
        subscription.closed = True


def test_websocket_validates_browser_origin(monkeypatch) -> None:
    monkeypatch.setattr(
        config,
        "CORS_ORIGINS",
        ("https://allowed.example.com", "https://krikbuzz.netlify.app"),
    )
    app.dependency_overrides[get_realtime_hub] = lambda: _MinimalHub()
    try:
        with TestClient(app) as client:
            # Explicit allowed Origins (including Netlify and default port) connect
            for origin in (
                "https://allowed.example.com",
                "HTTPS://ALLOWED.EXAMPLE.COM:443/",
                "https://krikbuzz.netlify.app",
            ):
                for url in ("/ws?matchId=demo&since=0", "/ws/matches/demo?since=0"):
                    with client.websocket_connect(url, headers={"origin": origin}) as ws:
                        ws.send_json({"type": "ping"})
                        assert ws.receive_json()["type"] == "pong"

            # Disallowed and malformed Origins are rejected with 1008
            for bad_origin in (
                "https://evil.example.com",
                "https://allowed.example.com/path",
                "https://allowed.example.com?x=1",
                "https://allowed.example.com#frag",
                "https://user@allowed.example.com",
                "https://user:pass@allowed.example.com",
                "https://allowed.example.com:abc",
                "https://allowed.example.com:99999",
                "https://allowed.example.com:0",
                "https://allowed.example.com:",
                "https://[::1",
                "https://[gg::1]",
                r"https://allowed.example.com\evil",
                "https://allowed.example.com%2fevil.com",
                "",
            ):
                for url in ("/ws?matchId=demo&since=0", "/ws/matches/demo?since=0"):
                    with pytest.raises(Exception) as exc_info:
                        with client.websocket_connect(
                            url, headers={"origin": bad_origin}
                        ):
                            pass
                    assert (
                        "1008" in str(exc_info.value)
                        or getattr(exc_info.value, "code", None) == 1008
                    ), f"origin {bad_origin!r} was not rejected"

            # Same-origin Host match is allowed (e.g. Vite proxy / reverse proxy)
            with client.websocket_connect(
                "/ws?matchId=demo&since=0",
                headers={"origin": "http://testserver"},
            ) as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json()["type"] == "pong"

            # Same-origin reverse-proxy HTTPS with x-forwarded-proto is allowed
            with client.websocket_connect(
                "/ws?matchId=demo&since=0",
                headers={
                    "origin": "https://proxy.example.com",
                    "host": "proxy.example.com:443",
                    "x-forwarded-proto": "https",
                },
            ) as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json()["type"] == "pong"

            # Missing Origin (non-browser client) is allowed
            with client.websocket_connect("/ws?matchId=demo&since=0") as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json()["type"] == "pong"
    finally:
        app.dependency_overrides.clear()
