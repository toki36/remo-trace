"""Entry point for the home camera relay."""

from __future__ import annotations

import logging
import signal
from threading import Event

from .config import ConfigurationError, Settings
from .relay import CameraRelay


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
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
