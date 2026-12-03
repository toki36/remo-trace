"""DEBUG でも websockets のフレーム・鍵がログに出ないことのテスト。"""

from __future__ import annotations

import logging

from home_camera.main import configure_logging

FRAME_MARKER = "FRAME-LEAK-MARKER"
KEY_MARKER = "KEY-LEAK-MARKER"
AUTH_MARKER = "TOKEN-LEAK-MARKER"


def test_debug_keeps_websockets_logs_at_info(caplog) -> None:
    root = logging.getLogger()
    websockets_logger = logging.getLogger("websockets")
    old_root = root.level
    old_websockets = websockets_logger.level
    try:
        configure_logging(logging.DEBUG)

        assert root.level == logging.DEBUG
        assert websockets_logger.level == logging.INFO

        with caplog.at_level(logging.DEBUG):
            logging.getLogger("home_camera.test").debug("app-debug-visible")
            logging.getLogger("websockets.client").debug(
                "> BINARY %s", FRAME_MARKER.encode()
            )
            logging.getLogger("websockets.client").debug(
                "> X-API-Key: %s", KEY_MARKER
            )
            logging.getLogger("websockets.client").debug(
                "> Authorization: Bearer %s", AUTH_MARKER
            )

        assert "app-debug-visible" in caplog.text
        assert FRAME_MARKER not in caplog.text
        assert KEY_MARKER not in caplog.text
        assert AUTH_MARKER not in caplog.text
    finally:
        root.setLevel(old_root)
        websockets_logger.setLevel(old_websockets)


def test_normal_start_with_log_level_debug_hides_frames(monkeypatch, caplog) -> None:
    """通常起動（main）で LOG_LEVEL=DEBUG でもフレーム・鍵を出さない。"""
    import sys
    import types

    from home_camera import main as main_module

    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(sys, "argv", ["home-camera"])
    fake_settings = types.SimpleNamespace(
        camera_url="http://camera/stream",
        cloud_ws_url="wss://cloud/ws/frames",
        target_fps=15.0,
        min_fps=1.0,
        send_queue_size=2,
        max_width=640,
        max_height=480,
        jpeg_quality=70,
    )
    monkeypatch.setattr(
        main_module.Settings, "from_env", classmethod(lambda cls: fake_settings)
    )

    class FakeRelay:
        def __init__(self, settings, stop=None) -> None:
            self.settings = settings

        def run(self) -> None:
            logging.getLogger("home_camera.test").debug("app-debug-visible")
            logging.getLogger("websockets.client").debug(
                "> BINARY %s", b"FRAME-LEAK-MARKER"
            )
            logging.getLogger("websockets.client").debug(
                "> X-API-Key: KEY-LEAK-MARKER"
            )

    monkeypatch.setattr(main_module, "CameraRelay", FakeRelay)

    with caplog.at_level(logging.DEBUG):
        assert main_module.main() == 0

    assert "app-debug-visible" in caplog.text
    assert "FRAME-LEAK-MARKER" not in caplog.text
    assert "KEY-LEAK-MARKER" not in caplog.text
