"""WS 入力のフレーム上限・寸法・レート・無通信・セッション上限のテスト。"""

from __future__ import annotations

import time

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from gesture_recognition.stream.websocket import WebSocketFrameSource


def _jpeg_with_size(width: int, height: int) -> bytes:
    # SOF0 マーカーに幅・高さを入れた最小のヘッダー（復号はしない）。
    components = b"\x03" + b"\x01\x11\x00" + b"\x02\x11\x01" + b"\x03\x11\x01"
    payload = b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + components
    length = (2 + len(payload)).to_bytes(2, "big")
    return b"\xff\xd8" + b"\xff\xc0" + length + payload + b"\xff\xd9"


def _url(source: WebSocketFrameSource) -> str:
    return f"ws://127.0.0.1:{source.port}/ws/frames"


def _start(**kwargs) -> WebSocketFrameSource:
    item = WebSocketFrameSource(host="127.0.0.1", port=0, **kwargs)
    item.start()
    return item


def _close_code(ws) -> int:
    try:
        ws.recv(timeout=3)
    except ConnectionClosed as exc:
        frame = exc.rcvd or exc.sent
        return frame.code if frame is not None else 1006
    raise AssertionError("connection did not close")


def test_frame_larger_than_limit_closes_4413() -> None:
    source = _start(max_frame_bytes=1000)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            ws.send(b"\xff\xd8" + b"x" * 1500)
            assert _close_code(ws) == 4413
    finally:
        source.stop()


def test_frame_dimensions_over_limit_closes_4413() -> None:
    source = _start(max_width=640, max_height=480)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            ws.send(_jpeg_with_size(1920, 1080))
            assert _close_code(ws) == 4413
    finally:
        source.stop()


def test_jpeg_without_dimensions_is_rejected() -> None:
    source = _start()
    try:
        with connect(_url(source), open_timeout=3) as ws:
            ws.send(b"\xff\xd8" + b"broken-header")
            time.sleep(0.2)
            assert source.read_latest() is None
            assert source.get_status().frames_received == 0
            # 壊れたヘッダーは捨てるだけで、接続は維持する。
            ws.send(_jpeg_with_size(320, 240))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and source.read_latest() is None:
                time.sleep(0.02)
            assert source.read_latest() is not None
    finally:
        source.stop()


def test_zero_dimensions_are_rejected() -> None:
    source = _start()
    try:
        with connect(_url(source), open_timeout=3) as ws:
            ws.send(_jpeg_with_size(0, 0))
            assert _close_code(ws) == 4413
    finally:
        source.stop()


def test_frame_within_limits_is_accepted() -> None:
    source = _start(max_width=640, max_height=480)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            data = _jpeg_with_size(640, 480)
            ws.send(data)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and source.read_latest() is None:
                time.sleep(0.02)
            frame = source.read_latest()
            assert frame is not None and frame.data == data
    finally:
        source.stop()


def test_receive_rate_limit_drops_frames() -> None:
    source = _start(max_fps=2)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            data = _jpeg_with_size(320, 240)
            for _ in range(8):
                ws.send(data)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and source.get_status().frames_dropped < 1:
                time.sleep(0.02)
            status = source.get_status()
            assert status.frames_received <= 2
            assert status.frames_dropped >= 1
            assert status.to_payload()["frames_dropped"] >= 1
            # 制限は接続を切らない（次の 1 秒で再び受理される）。
            time.sleep(1.1)
            ws.send(data)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and source.get_status().frames_received <= status.frames_received:
                time.sleep(0.02)
            assert source.get_status().frames_received > status.frames_received
    finally:
        source.stop()


def test_idle_connection_closes_4408() -> None:
    source = _start(idle_timeout_seconds=0.5)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            assert _close_code(ws) == 4408
    finally:
        source.stop()


def test_session_limit_closes_1000_and_reconnects() -> None:
    source = _start(session_seconds=0.5, idle_timeout_seconds=10)
    try:
        with connect(_url(source), open_timeout=3) as ws:
            assert _close_code(ws) == 1000
        # 中継は新しい接続で再接続し、新しいフレームが届く。
        with connect(_url(source), open_timeout=3) as ws:
            data = _jpeg_with_size(320, 240)
            ws.send(data)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and source.read_latest() is None:
                time.sleep(0.02)
            frame = source.read_latest()
            assert frame is not None and frame.data == data
    finally:
        source.stop()
