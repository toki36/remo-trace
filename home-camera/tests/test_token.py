"""§2.1 / §9-2・8: home-camera の HMAC トークン発行と設定。"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from queue import Queue

import pytest
from websockets.sync.server import serve

from home_camera.config import ConfigurationError, Settings
from home_camera.uploader import CloudError, WebSocketSender

KID = "k1"
SECRET = "secret-value"


def start_server(handler):
    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def stop_server(server, thread) -> None:
    server.shutdown()
    thread.join(timeout=5)


def parse_token(authorization: str) -> tuple[str, str, int, str]:
    assert authorization.startswith("Bearer ")
    version, kid, exp, signature = authorization[len("Bearer ") :].split(".")
    return version, kid, int(exp), signature


def expected_signature(kid: str, exp: int) -> str:
    signed = f"v1.{kid}.{exp}".encode("ascii")
    return hmac.new(SECRET.encode("utf-8"), signed, hashlib.sha256).hexdigest()


def test_connect_sends_a_five_minute_hmac_token() -> None:
    received: Queue = Queue()

    def handler(connection):
        received.put(connection.request.headers.get("Authorization"))

    server, port, thread = start_server(handler)
    sender = WebSocketSender(
        f"ws://127.0.0.1:{port}/ws/frames",
        token_kid=KID,
        token_secret=SECRET,
        open_timeout_seconds=5,
    )
    try:
        sender.connect()
        authorization = received.get(timeout=5)
    finally:
        sender.close()
        stop_server(server, thread)

    version, kid, exp, signature = parse_token(authorization)
    assert version == "v1"
    assert kid == KID
    assert 295 <= exp - int(time.time()) <= 305
    assert hmac.compare_digest(signature, expected_signature(kid, exp))


def test_token_is_reissued_when_less_than_a_minute_remains(monkeypatch) -> None:
    received: Queue = Queue()

    def handler(connection):
        received.put(connection.request.headers.get("Authorization"))

    server, port, thread = start_server(handler)
    times = iter([1_000_000, 1_000_241])
    monkeypatch.setattr("home_camera.uploader._now", lambda: next(times))
    sender = WebSocketSender(
        f"ws://127.0.0.1:{port}/ws/frames",
        token_kid=KID,
        token_secret=SECRET,
        open_timeout_seconds=5,
    )
    try:
        sender.connect()
        first = parse_token(received.get(timeout=5))
        sender.close()
        sender.connect()
        second = parse_token(received.get(timeout=5))
    finally:
        sender.close()
        stop_server(server, thread)

    assert first[2] == 1_000_300
    assert second[2] == 1_000_541
    assert second[3] == expected_signature(second[1], second[2])


def test_legacy_api_key_is_still_sent_without_token_settings() -> None:
    received: Queue = Queue()

    def handler(connection):
        received.put(connection.request.headers.get("X-API-Key"))

    server, port, thread = start_server(handler)
    sender = WebSocketSender(
        f"ws://127.0.0.1:{port}/ws/frames", "legacy-key", open_timeout_seconds=5
    )
    try:
        sender.connect()
        assert received.get(timeout=5) == "legacy-key"
    finally:
        sender.close()
        stop_server(server, thread)


def test_token_and_secret_do_not_appear_in_url_error_or_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    token = WebSocketSender(
        "wss://example.invalid/ws/frames",
        token_kid=KID,
        token_secret=SECRET,
        open_timeout_seconds=1,
    )

    with pytest.raises(CloudError) as error:
        token.connect()

    assert SECRET not in str(error.value)
    assert SECRET not in token._url
    product_log = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("home_camera")
    )
    assert SECRET not in product_log
    assert "v1." not in product_log


def _set_env(monkeypatch, **values) -> None:
    base = {
        "CAMERA_URL": "http://camera.local/stream",
        "CLOUD_WS_URL": "wss://recognition.example/ws/frames",
        "CLOUD_API_KEY": "",
        "CLOUD_TOKEN_KID": "",
        "CLOUD_TOKEN_SECRET": "",
    }
    base.update(values)
    for name, value in base.items():
        monkeypatch.setenv(name, value)


def test_token_settings_allow_starting_without_legacy_key(monkeypatch) -> None:
    _set_env(monkeypatch, CLOUD_TOKEN_KID=KID, CLOUD_TOKEN_SECRET=SECRET)

    settings = Settings.from_env()

    assert settings.cloud_api_key == ""
    assert settings.cloud_token_kid == KID
    assert settings.cloud_token_secret == SECRET


def test_incomplete_or_invalid_token_settings_are_rejected(monkeypatch) -> None:
    _set_env(monkeypatch, CLOUD_TOKEN_KID=KID)
    with pytest.raises(ConfigurationError, match="CLOUD_TOKEN_KID"):
        Settings.from_env()

    _set_env(monkeypatch, CLOUD_TOKEN_KID="BAD-KID", CLOUD_TOKEN_SECRET=SECRET)
    with pytest.raises(ConfigurationError, match="CLOUD_TOKEN_KID"):
        Settings.from_env()

    _set_env(monkeypatch)
    with pytest.raises(ConfigurationError, match="CLOUD_API_KEY"):
        Settings.from_env()
