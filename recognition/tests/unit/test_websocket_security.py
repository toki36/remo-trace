"""§9 の実装確認: 認証順序・同時接続・フレーム上限・映像/鍵の非出力。"""

from __future__ import annotations

import json
import logging
import time

import cv2
import numpy as np
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from gesture_recognition.stream.websocket import WebSocketFrameSource

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"
AUTH_MARKER = "AUTH-LEAK-MARKER-9a1"
FRAME_MARKER = b"FRAME-LEAK-MARKER-9a1"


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
    item = WebSocketFrameSource(host="127.0.0.1", port=0, api_key="secret-key")
    item.start()
    try:
        yield item
    finally:
        item.stop()


def test_bad_key_is_rejected_before_processing_and_slot(
    source: WebSocketFrameSource, caplog: pytest.LogCaptureFixture
) -> None:
    """§9 #1/#3/#5: 認証前はフレームを処理せず、枠も取らない。鍵は INFO ログに出さない。"""
    caplog.set_level(logging.INFO)
    with pytest.raises(InvalidStatus) as rejected:
        with connect(
            _url(source),
            additional_headers={"X-API-Key": AUTH_MARKER},
            open_timeout=3,
        ):
            pass

    assert rejected.value.response.status_code == 401
    status = source.get_status()
    assert status.frames_received == 0
    assert status.connections == 0
    assert AUTH_MARKER not in caplog.text

    # 不正鍵が枠を取っていれば、正しい鍵の接続が 429 になるはず。
    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as ws:
        ws.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)


@pytest.mark.xfail(
    strict=True,
    reason="websockets の DEBUG ログがリクエストヘッダーを出す（backlog #213）",
)
def test_bad_key_is_not_logged_at_debug(
    source: WebSocketFrameSource, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(InvalidStatus):
        with connect(
            _url(source),
            additional_headers={"X-API-Key": AUTH_MARKER},
            open_timeout=3,
        ):
            pass

    assert AUTH_MARKER not in caplog.text


def test_second_authenticated_connection_is_rejected(
    source: WebSocketFrameSource,
) -> None:
    """§9 #3: 認証済みの1本目がある間、2本目は 429。"""
    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as first:
        with pytest.raises(InvalidStatus) as rejected:
            with connect(
                _url(source),
                additional_headers={"X-API-Key": "secret-key"},
                open_timeout=3,
            ):
                pass
        assert rejected.value.response.status_code == 429
        first.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)


def test_oversized_frame_is_not_stored() -> None:
    """§9 #4: 1フレームの上限を超えるデータは保持しない。"""
    item = WebSocketFrameSource(host="127.0.0.1", port=0, max_frame_bytes=1024)
    item.start()
    try:
        with connect(_url(item), open_timeout=3) as ws:
            try:
                ws.send(b"\xff\xd8" + b"0" * 4096 + b"\xff\xd9")
            except (ConnectionClosed, OSError):
                pass
        assert item.read_latest() is None
        assert item.get_status().frames_received == 0
    finally:
        item.stop()


def test_frame_and_authorization_are_not_logged_or_written(
    source: WebSocketFrameSource,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§9 #5: INFO（既定）ではフレーム・Authorization をログ/一時ファイル/状態に出さない。"""
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.INFO)
    frame = b"\xff\xd8" + FRAME_MARKER + b"\xff\xd9"
    hex_marker = FRAME_MARKER.hex(" ")

    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as ws:
        ws.send(frame)
        assert _wait_until(lambda: source.read_latest() is not None)
        # 不正なテキストはエラー文字列に残るが、本文（マーカー）は含めない。
        ws.send("TEXT-" + FRAME_MARKER.decode())
        assert _wait_until(
            lambda: source.get_status().last_error == "frame must be binary JPEG data"
        )

    status_payload = json.dumps(source.get_status().to_payload())
    assert FRAME_MARKER.decode() not in caplog.text
    assert hex_marker not in caplog.text
    assert FRAME_MARKER.decode() not in status_payload
    assert list(tmp_path.iterdir()) == []


@pytest.mark.xfail(
    strict=True,
    reason="websockets の DEBUG ログがバイナリを hex で出す（backlog #213）",
)
def test_frame_is_not_logged_at_debug(
    source: WebSocketFrameSource, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    frame = b"\xff\xd8" + FRAME_MARKER + b"\xff\xd9"

    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as ws:
        ws.send(frame)
        assert _wait_until(lambda: source.read_latest() is not None)

    assert FRAME_MARKER.hex(" ") not in caplog.text


@pytest.mark.xfail(
    strict=True,
    reason="設計 §9 #4 の寸法検査（1280x960）が未実装（backlog #211）",
)
def test_oversized_dimensions_are_rejected(source: WebSocketFrameSource) -> None:
    image = np.zeros((1200, 1600, 3), dtype=np.uint8)
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok

    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as ws:
        ws.send(buffer.tobytes())
        time.sleep(0.5)

    assert source.read_latest() is None
