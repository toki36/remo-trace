"""§2.1 / §9-2・8・11・12・13・16: HMAC トークンの検証と鍵の読み直し。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from gesture_recognition.config import Settings
from gesture_recognition.stream.websocket import WebSocketFrameSource

KID = "k1"
SECRET = "secret-one"


def jpeg(width: int = 64, height: int = 64) -> bytes:
    ok, buffer = cv2.imencode(".jpg", np.zeros((height, width, 3), np.uint8))
    assert ok
    return buffer.tobytes()


def make_token(
    kid: str = KID,
    secret: str = SECRET,
    *,
    exp_delta: int = 300,
    version: str = "v1",
    signature: str | None = None,
) -> str:
    exp = int(time.time()) + exp_delta
    signed = f"{version}.{kid}.{exp}".encode("ascii")
    digest = signature or hmac.new(
        secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return f"{version}.{kid}.{exp}.{digest}"


def write_keys(path: Path, keys: dict[str, str]) -> None:
    path.write_text(json.dumps(keys), encoding="utf-8")


def make_source(
    tmp_path: Path,
    keys: dict[str, str] | None = None,
    *,
    api_key: str = "",
    allow_legacy: bool = False,
    key_check_seconds: float = 60.0,
) -> tuple[WebSocketFrameSource, Path]:
    path = tmp_path / "keys.json"
    write_keys(path, keys if keys is not None else {KID: SECRET})
    source = WebSocketFrameSource(
        host="127.0.0.1",
        port=0,
        api_key=api_key,
        keys_file=str(path),
        allow_legacy_key=allow_legacy,
        key_check_seconds=key_check_seconds,
        idle_timeout_seconds=10.0,
        session_seconds=60.0,
    )
    source.start()
    return source, path


def url(source: WebSocketFrameSource) -> str:
    return f"ws://127.0.0.1:{source.port}/ws/frames"


def connect_with(source: WebSocketFrameSource, token: str):
    return connect(
        url(source),
        additional_headers={"Authorization": f"Bearer {token}"},
        open_timeout=3,
    )


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_valid_token_is_accepted_and_frame_is_stored(tmp_path: Path) -> None:
    source, _ = make_source(tmp_path)
    try:
        with connect_with(source, make_token()) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)
    finally:
        source.stop()


@pytest.mark.parametrize(
    "token",
    [
        make_token(signature="00" * 32),
        make_token(secret="wrong-secret"),
        make_token(kid="unknown"),
        make_token(version="v2"),
        make_token(exp_delta=-61),
        make_token(exp_delta=420),
        "Bearer v1.bad kid.1234." + "0" * 64,
        "not-a-bearer-token",
    ],
)
def test_invalid_tokens_are_rejected(tmp_path: Path, token: str) -> None:
    source, _ = make_source(tmp_path)
    try:
        header = token if token.startswith("Bearer ") else f"Bearer {token}"
        with pytest.raises(InvalidStatus) as rejected:
            with connect(
                url(source),
                additional_headers={"Authorization": header},
                open_timeout=3,
            ):
                pass
        assert rejected.value.response.status_code == 401
    finally:
        source.stop()


def test_clock_skew_within_60_seconds_is_accepted(tmp_path: Path) -> None:
    source, _ = make_source(tmp_path)
    try:
        with connect_with(source, make_token(exp_delta=-30)) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)
    finally:
        source.stop()


def test_keys_are_reloaded_and_old_kid_is_rejected(tmp_path: Path) -> None:
    source, path = make_source(tmp_path)
    try:
        with connect_with(source, make_token()) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)

        write_keys(path, {"k2": "secret-two"})
        with pytest.raises(InvalidStatus) as rejected:
            with connect_with(source, make_token()) as ws:
                pass
        assert rejected.value.response.status_code == 401

        with connect_with(source, make_token(kid="k2", secret="secret-two")) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)
    finally:
        source.stop()


def test_missing_or_broken_key_list_fails_closed(tmp_path: Path) -> None:
    source, path = make_source(tmp_path)
    try:
        path.unlink()
        with pytest.raises(InvalidStatus) as missing:
            with connect_with(source, make_token()):
                pass
        assert missing.value.response.status_code == 401

        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(InvalidStatus) as broken:
            with connect_with(source, make_token()):
                pass
        assert broken.value.response.status_code == 401

        write_keys(path, {"": SECRET})
        with pytest.raises(InvalidStatus) as empty_kid:
            with connect_with(source, make_token()):
                pass
        assert empty_kid.value.response.status_code == 401
    finally:
        source.stop()


def test_revoked_kid_closes_existing_connection_with_4401(tmp_path: Path) -> None:
    source, path = make_source(tmp_path, key_check_seconds=0.2)
    try:
        with connect_with(source, make_token()) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)

            write_keys(path, {"k2": "secret-two"})
            with pytest.raises(ConnectionClosed) as closed:
                ws.recv(timeout=3)
            assert closed.value.rcvd.code == 4401
    finally:
        source.stop()


def test_migration_accepts_both_legacy_and_hmac(tmp_path: Path) -> None:
    source, _ = make_source(tmp_path, api_key="legacy-key", allow_legacy=True)
    try:
        with connect(
            url(source),
            additional_headers={"X-API-Key": "legacy-key"},
            open_timeout=3,
        ) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)

        with connect_with(source, make_token()) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest(after_sequence=1) is not None)
    finally:
        source.stop()


def test_legacy_key_is_rejected_after_migration(tmp_path: Path) -> None:
    source, _ = make_source(tmp_path, api_key="legacy-key", allow_legacy=False)
    try:
        with pytest.raises(InvalidStatus) as rejected:
            with connect(
                url(source),
                additional_headers={"X-API-Key": "legacy-key"},
                open_timeout=3,
            ):
                pass
        assert rejected.value.response.status_code == 401

        # HMAC は引き続き通る。
        with connect_with(source, make_token()) as ws:
            ws.send(jpeg())
            assert wait_until(lambda: source.read_latest() is not None)
    finally:
        source.stop()


def test_config_reads_infra_keys_file_and_legacy_flag(monkeypatch) -> None:
    monkeypatch.setenv("INPUT_MODE", "websocket")
    monkeypatch.setenv("CAMERA_ID", "camera-1")
    monkeypatch.setenv("GO_API_URL", "http://backend/internal/detections")
    monkeypatch.setenv("GO_API_KEY", "key")
    monkeypatch.setenv(
        "RECOGNITION_INGEST_KEYS_FILE", "/etc/recognition-keys/keys.json"
    )
    monkeypatch.setenv("RECOGNITION_ALLOW_LEGACY_KEY", "true")
    monkeypatch.delenv("WS_KEYS_FILE", raising=False)
    monkeypatch.delenv("WS_API_KEY", raising=False)

    settings = Settings.from_env()

    assert settings.websocket_keys_file == "/etc/recognition-keys/keys.json"
    assert settings.websocket_allow_legacy_key is True


def test_headerless_connection_is_rejected_when_keys_file_is_set(
    tmp_path: Path,
) -> None:
    source, _ = make_source(tmp_path)
    try:
        with pytest.raises(InvalidStatus) as rejected:
            with connect(url(source), open_timeout=3):
                pass
        assert rejected.value.response.status_code == 401
    finally:
        source.stop()


def test_missing_or_broken_keys_file_rejects_headerless_connection(
    tmp_path: Path,
) -> None:
    source, path = make_source(tmp_path)
    try:
        path.unlink()
        with pytest.raises(InvalidStatus) as missing:
            with connect(url(source), open_timeout=3):
                pass
        assert missing.value.response.status_code == 401

        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(InvalidStatus) as broken:
            with connect(url(source), open_timeout=3):
                pass
        assert broken.value.response.status_code == 401
    finally:
        source.stop()


def test_legacy_key_is_rejected_without_keys_file(tmp_path: Path) -> None:
    """api_key があるのに旧鍵を許可しない場合、鍵ファイルが無くても通さない。"""
    source = WebSocketFrameSource(
        host="127.0.0.1",
        port=0,
        api_key="legacy-key",
        allow_legacy_key=False,
    )
    source.start()
    try:
        with pytest.raises(InvalidStatus) as rejected:
            with connect(
                url(source),
                additional_headers={"X-API-Key": "legacy-key"},
                open_timeout=3,
            ):
                pass
        assert rejected.value.response.status_code == 401

        with pytest.raises(InvalidStatus) as headerless:
            with connect(url(source), open_timeout=3):
                pass
        assert headerless.value.response.status_code == 401
    finally:
        source.stop()
