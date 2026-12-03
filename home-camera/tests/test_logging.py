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
