"""§9 の実装確認: 認証順序・同時接続・フレーム上限・映像/鍵の非出力。"""

from __future__ import annotations

import json
import logging
import time
from threading import Event, Thread

import cv2
import numpy as np
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from gesture_recognition.delivery.null import NullDeliveryClient
from gesture_recognition.domain.models import LandmarkFrame
from gesture_recognition.stream.websocket import WebSocketFrameSource
from gesture_recognition.worker import RecognitionWorker

def _jpeg(width: int = 640, height: int = 480, marker: bytes = b"") -> bytes:
    """SOF0（正の寸法）を持つ最小のテスト用 JPEG。

    認識側はヘッダーだけを読み、復号しない。マーカーは SOF0 の後ろに
    置くため、寸法検査を通過したうえでログ・状態への漏えいを確認できる。
    """
    sof = (
        b"\xff\xc0\x00\x07\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
    )
    return b"\xff\xd8" + sof + marker + b"\xff\xd9"


JPEG = _jpeg()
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


def _product_log_text(caplog: pytest.LogCaptureFixture) -> str:
    """製品側ロガー（gesture_recognition.*）の出力だけを返す。

    websockets など第三者ライブラリの DEBUG 出力は別 issue #213 で扱う。
    """
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("gesture_recognition")
    )


class _NoopEngine:
    def update(self, _landmarks):
        return ()


class _RecordingDetector:
    """呼ばれた回数を記録する差し替え用 detector。

    return_landmarks=False のときは、認証失敗で呼ばれてはいけないことを
    検出するために例外にする。
    """

    def __init__(self, *, return_landmarks: bool) -> None:
        self.calls = 0
        self._return_landmarks = return_landmarks

    def detect(self, frame):
        self.calls += 1
        if not self._return_landmarks:
            raise AssertionError("detector must not be called for unauthenticated input")
        return LandmarkFrame(captured_at=frame.captured_at, pose={}, hands=())

    def close(self) -> None:
        pass


def _start_worker(detector: _RecordingDetector):
    source = WebSocketFrameSource(host="127.0.0.1", port=0, api_key="secret-key", allow_legacy_key=True)
    worker = RecognitionWorker(
        camera_id="test-camera",
        source=source,
        detector=detector,
        engine=_NoopEngine(),
        client=NullDeliveryClient(),
    )
    stop = Event()
    thread = Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    assert _wait_until(lambda: source.get_status().state == "listening")
    return source, stop, thread


def _stop_worker(stop: Event, thread: Thread) -> None:
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()


@pytest.fixture
def source() -> WebSocketFrameSource:
    item = WebSocketFrameSource(host="127.0.0.1", port=0, api_key="secret-key", allow_legacy_key=True)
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


def test_bad_key_is_not_logged_by_product_loggers_at_debug(
    source: WebSocketFrameSource, caplog: pytest.LogCaptureFixture
) -> None:
    """§9 #5（製品側）: DEBUG でも製品ロガーは鍵を出さない。

    第三者 websockets の DEBUG 出力は #213 で別途扱う。
    """
    caplog.set_level(logging.DEBUG)
    with pytest.raises(InvalidStatus):
        with connect(
            _url(source),
            additional_headers={"X-API-Key": AUTH_MARKER},
            open_timeout=3,
        ):
            pass

    assert AUTH_MARKER not in _product_log_text(caplog)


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
    frame = _jpeg(marker=FRAME_MARKER)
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


def test_frame_is_not_logged_by_product_loggers_at_debug(
    source: WebSocketFrameSource, caplog: pytest.LogCaptureFixture
) -> None:
    """§9 #5（製品側）: DEBUG でも製品ロガーはフレームを出さない。

    第三者 websockets の DEBUG 出力は #213 で別途扱う。
    """
    caplog.set_level(logging.DEBUG)
    frame = _jpeg(marker=FRAME_MARKER)

    with connect(
        _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
    ) as ws:
        ws.send(frame)
        assert _wait_until(lambda: source.read_latest() is not None)

    text = _product_log_text(caplog)
    assert FRAME_MARKER.decode() not in text
    assert FRAME_MARKER.hex(" ") not in text


def test_unauthenticated_connection_never_reaches_the_worker_detector() -> None:
    """§9 #1: 認証失敗ではワーカーがモデル初期化・JPEG 復号を呼ばない。"""
    detector = _RecordingDetector(return_landmarks=False)
    source, stop, thread = _start_worker(detector)
    try:
        for _ in range(3):
            with pytest.raises(InvalidStatus):
                with connect(
                    _url(source),
                    additional_headers={"X-API-Key": "wrong"},
                    open_timeout=3,
                ):
                    pass
        time.sleep(0.2)
        assert source.get_status().frames_received == 0
        assert detector.calls == 0
    finally:
        _stop_worker(stop, thread)


def test_authenticated_connection_reaches_the_worker_detector() -> None:
    """§9 #1 の対照: 正しい鍵のフレームはワーカーの detector まで到達する。"""
    detector = _RecordingDetector(return_landmarks=True)
    source, stop, thread = _start_worker(detector)
    try:
        with connect(
            _url(source), additional_headers={"X-API-Key": "secret-key"}, open_timeout=3
        ) as ws:
            ws.send(JPEG)
            assert _wait_until(lambda: detector.calls >= 1)
        assert detector.calls >= 1
        assert source.get_status().frames_received >= 1
    finally:
        _stop_worker(stop, thread)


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
