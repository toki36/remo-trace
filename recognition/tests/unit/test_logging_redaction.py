"""DEBUG でも websockets のフレーム・鍵がログに出ないことのテスト。"""

from __future__ import annotations

import logging

from gesture_recognition.observability.logging import configure_logging

FRAME_MARKER = "FRAME-LEAK-MARKER"
HEX_MARKER = "ff d8 ff e0"
KEY_MARKER = "KEY-LEAK-MARKER"
AUTH_MARKER = "TOKEN-LEAK-MARKER"


def test_debug_keeps_websockets_logs_at_info(caplog) -> None:
    root = logging.getLogger()
    websockets_logger = logging.getLogger("websockets")
    old_root = root.level
    old_websockets = websockets_logger.level
    try:
        configure_logging("DEBUG")

        # アプリ全体は DEBUG のまま。
        assert root.level == logging.DEBUG
        # websockets だけ INFO 以上に固定される。
        assert websockets_logger.level == logging.INFO

        with caplog.at_level(logging.DEBUG):
            # 通常のアプリログは DEBUG で出る。
            logging.getLogger("app.test").debug("app-debug-visible")
            # websockets が DEBUG で出そうとするフレーム・鍵。
            logging.getLogger("websockets.server").debug(
                "> BINARY %s [25 bytes]", FRAME_MARKER.encode()
            )
            logging.getLogger("websockets.protocol").debug(
                "< TEXT %s", HEX_MARKER
            )
            logging.getLogger("websockets.client").debug(
                "> X-API-Key: %s", KEY_MARKER
            )
            logging.getLogger("websockets.server").debug(
                "> Authorization: Bearer %s", AUTH_MARKER
            )

        assert "app-debug-visible" in caplog.text
        assert FRAME_MARKER not in caplog.text
        assert HEX_MARKER not in caplog.text
        assert KEY_MARKER not in caplog.text
        assert AUTH_MARKER not in caplog.text
    finally:
        root.setLevel(old_root)
        websockets_logger.setLevel(old_websockets)
