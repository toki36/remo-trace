"""§9 の実装確認: 鍵の非出力、TLS 検証、非 localhost の ws 拒否、フレーム非保存。"""

from __future__ import annotations

import logging
import threading
from threading import Event
from unittest.mock import patch

import pytest
from PIL import Image
from websockets.sync.server import serve

from home_camera.config import ConfigurationError, Settings
from home_camera.relay import CameraRelay
from home_camera.uploader import CloudError, WebSocketSender

KEY = "SECRET-KEY-MARKER-7c2"
FRAME_MARKER = b"FRAME-LEAK-MARKER-7c2"


def _settings(**overrides) -> Settings:
    values = dict(
        camera_url="http://camera.local/stream",
        cloud_ws_url="wss://example.invalid/ws/frames",
        cloud_api_key=KEY,
        target_fps=2.0,
        max_width=160,
        max_height=120,
        jpeg_quality=70,
        log_interval_seconds=60.0,
        backoff_initial_seconds=0.001,
        backoff_max_seconds=0.004,
    )
    values.update(overrides)
    return Settings(**values)


def test_api_key_is_not_in_url_or_error() -> None:
    """§9 #7: 鍵は URL に付かず、接続失敗の例外にも出ない。"""
    sender = WebSocketSender(
        "wss://example.invalid/ws/frames", KEY, open_timeout_seconds=1
    )

    with pytest.raises(CloudError) as error:
        sender.connect()

    assert KEY not in str(error.value)
    assert KEY not in sender._url


def test_tls_verification_uses_default_context() -> None:
    """§9 #6: 証明書検証を無効化する ssl 設定を渡していない。"""
    with patch("home_camera.uploader.connect") as connect:
        sender = WebSocketSender("wss://example.invalid/ws/frames", KEY)
        sender.connect()

    assert "ssl" not in connect.call_args.kwargs


@pytest.mark.xfail(
    strict=True,
    reason="設計 §2/§9 #9: 非 localhost の ws:// 拒否が未実装（backlog #212）",
)
def test_non_local_ws_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAMERA_URL", "http://camera.local/stream")
    monkeypatch.setenv("CLOUD_WS_URL", "ws://example.com/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", KEY)
    monkeypatch.delenv("CAMERA_USERNAME", raising=False)
    monkeypatch.delenv("CAMERA_PASSWORD", raising=False)

    with pytest.raises(ConfigurationError):
        Settings.from_env()


def test_relay_does_not_log_frames_or_write_files(
    caplog: pytest.LogCaptureFixture, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§9 #5: 受信フレームを DEBUG でもログ・ファイルに出さない。"""
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.DEBUG)
    stop = Event()

    frame_path = tmp_path / "frame.jpg"
    Image.new("RGB", (320, 240), (30, 90, 200)).save(
        frame_path, format="JPEG", comment=FRAME_MARKER
    )
    frame_bytes = frame_path.read_bytes()
    frame_path.unlink()

    class Camera:
        def frames(self):
            yield frame_bytes

    class Sender:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        def connect(self) -> None:
            pass

        def send(self, payload: bytes) -> None:
            self.sent.append(payload)
            stop.set()

        def close(self) -> None:
            pass

    relay = CameraRelay(_settings(), camera=Camera(), sender=Sender(), stop=stop)
    relay.run()

    assert stop.is_set()
    assert FRAME_MARKER.decode() not in caplog.text
    assert list(tmp_path.iterdir()) == []


def test_websockets_debug_does_not_log_key_or_frame_product_side(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """§9 #5（製品側）: DEBUG でも home_camera ロガーは鍵・フレームを出さない。

    第三者 websockets の DEBUG 出力は #213 で別途扱う。
    """
    caplog.set_level(logging.DEBUG)

    def handler(connection) -> None:
        connection.recv(timeout=5)

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    sender = WebSocketSender(
        f"ws://127.0.0.1:{port}/ws/frames", KEY, open_timeout_seconds=5
    )
    try:
        sender.connect()
        sender.send(b"\xff\xd8" + FRAME_MARKER + b"\xff\xd9")
    finally:
        sender.close()
        server.shutdown()
        thread.join(timeout=5)

    product_log = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("home_camera")
    )
    assert KEY not in product_log
    assert FRAME_MARKER.hex(" ") not in product_log
