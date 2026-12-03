"""Entry point for the home camera relay."""

from __future__ import annotations

import logging
import signal
from threading import Event

from .config import ConfigurationError, Settings
from .relay import CameraRelay


def configure_logging(level: int = logging.INFO) -> None:
    """Set up logs and keep the websockets library from logging frames or keys.

    websockets は DEBUG でフレームのバイト列・ハンドシェイクのヘッダー
    （X-API-Key を含む）を出す。DEBUG を指定しても、このライブラリのログは
    INFO 以上に固定する。"""
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    # basicConfig は既存ハンドラーがあると level を変えないため、明示する。
    logging.getLogger().setLevel(level)
    logging.getLogger("websockets").setLevel(logging.INFO)


def main() -> int:
    configure_logging()
    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        logging.error("configuration error: %s", exc)
        return 2

    logging.info(
        "starting: camera=%s cloud=%s fps=%.1f max=%dx%d quality=%d",
        settings.camera_url,
        settings.cloud_ws_url,
        settings.target_fps,
        settings.max_width,
        settings.max_height,
        settings.jpeg_quality,
    )
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    CameraRelay(settings, stop=stop).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
