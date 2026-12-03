"""WebSocket フレーム入力（認証・同時接続・切断・フレーム処理）のテスト。"""

from __future__ import annotations

import base64
import time
import urllib.request

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from gesture_recognition.stream.websocket import WebSocketFrameSource

# 1x1 の正常な JPEG（SOF に 1x1 を持つ）。寸法検査を通すために実データを使う。
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _url(source: WebSocketFrameSource) -> str:
    return f"ws://127.0.0.1:{source.port}/ws/frames"


@pytest.fixture
def source() -> WebSocketFrameSource:
    item = WebSocketFrameSource(host="127.0.0.1", port=0, api_key="", stale_after_seconds=3.0)
    item.start()
    try:
        yield item
    finally:
        item.stop()


def test_health_endpoint_returns_200(source: WebSocketFrameSource) -> None:
    with urllib.request.urlopen(f"http://127.0.0.1:{source.port}/healthz", timeout=3) as response:
        assert response.status == 200
        assert response.read() == b"ok"


def test_auth_is_required_when_key_is_set() -> None:
    item = WebSocketFrameSource(host="127.0.0.1", port=0, api_key="secret-key", allow_legacy_key=True)
    item.start()
    try:
        with pytest.raises(InvalidStatus) as missing:
            with connect(_url(item), open_timeout=3):
                pass
        assert missing.value.response.status_code == 401

        with pytest.raises(InvalidStatus) as wrong:
            with connect(_url(item), additional_headers={"X-API-Key": "wrong"}, open_timeout=3):
                pass
        assert wrong.value.response.status_code == 401

        with connect(_url(item), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3) as ws:
            ws.send(JPEG)
            assert _wait_until(lambda: item.read_latest() is not None)
        frame = item.read_latest()
        assert frame is not None and frame.data == JPEG
    finally:
        item.stop()


def test_auth_is_disabled_when_key_is_empty(source: WebSocketFrameSource) -> None:
    with connect(_url(source), open_timeout=3) as ws:
        ws.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)


def test_second_connection_is_rejected(source: WebSocketFrameSource) -> None:
    with connect(_url(source), open_timeout=3) as first:
        # ハンドラが接続枠を立てるまで待つ（接続直後は 0 のことがある）。
        assert _wait_until(lambda: source.get_status().connections == 1)
        with pytest.raises(InvalidStatus) as rejected:
            with connect(_url(source), open_timeout=3):
                pass
        assert rejected.value.response.status_code == 429
        first.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)

    # 切断後は再接続できる。
    assert _wait_until(lambda: source.get_status().connections == 0)
    with connect(_url(source), open_timeout=3) as again:
        again.send(JPEG)


def test_invalid_frames_are_ignored(source: WebSocketFrameSource) -> None:
    with connect(_url(source), open_timeout=3) as ws:
        ws.send("not binary")
        ws.send(b"\x00\x01not jpeg")
        ws.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)

    frame = source.read_latest()
    assert frame is not None and frame.data == JPEG
    status = source.get_status()
    assert status.frames_received >= 1
    assert status.to_payload()["source_type"] == "websocket"


def test_connection_survives_after_handshake_timeout() -> None:
    """接続済みの枠は時間が経っても解放されず、2 本目・3 本目を拒否し続ける。"""
    item = WebSocketFrameSource(
        host="127.0.0.1", port=0, handshake_timeout_seconds=0.5
    )
    item.start()
    try:
        with connect(_url(item), open_timeout=3) as first:
            time.sleep(0.9)
            with pytest.raises(InvalidStatus) as rejected:
                with connect(_url(item), open_timeout=3):
                    pass
            assert rejected.value.response.status_code == 429

            # 拒否された接続が、1 本目の枠を消していないこと。
            first.send(JPEG)
            assert _wait_until(lambda: item.read_latest() is not None)
            assert item.get_status().connections == 1

            with pytest.raises(InvalidStatus) as third:
                with connect(_url(item), open_timeout=3):
                    pass
            assert third.value.response.status_code == 429
    finally:
        item.stop()
