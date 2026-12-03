"""Entry point for the home camera relay."""

from __future__ import annotations

import logging
import os
import signal
from argparse import ArgumentParser
from threading import Event

from .config import ConfigurationError, Settings
from .relay import CameraRelay
from .self_test import run_self_test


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
    parser = ArgumentParser(description="Relay an ESP32 MJPEG stream to the cloud recognition service")
    parser.add_argument("--self-test", action="store_true", help="measure upload bandwidth and RTT, then exit")
    parser.add_argument("--duration", type=float, default=20.0, help="self-test seconds (5-120, default 20)")
    parser.add_argument("--frame-bytes", type=int, default=30_000, help="self-test payload bytes (default 30000)")
    args = parser.parse_args()

    # LOG_LEVEL=DEBUG でも websockets のフレーム・鍵ログは INFO に固定される。
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    configure_logging(getattr(logging, level_name, logging.INFO))

    if args.self_test:
        if not 5 <= args.duration <= 120:
            print("NG: --duration must be between 5 and 120 seconds")
            return 2
        if args.frame_bytes < 1024:
            print("NG: --frame-bytes must be at least 1024")
            return 2
        return run_self_test(args.duration, args.frame_bytes)

    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        logging.error("configuration error: %s", exc)
        return 2

    logging.info(
        "starting: camera=%s cloud=%s fps=%.1f min_fps=%.1f max=%dx%d quality=%d queue=%d",
        settings.camera_url,
        settings.cloud_ws_url,
        settings.target_fps,
        settings.min_fps,
        settings.max_width,
        settings.max_height,
        settings.jpeg_quality,
        settings.send_queue_size,
    )
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    CameraRelay(settings, stop=stop).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
