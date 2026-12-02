"""Entry point for the home relay."""

from __future__ import annotations

import logging
import signal
from argparse import ArgumentParser
from threading import Event

from .clients import IRController, RelayCloud
from .config import ConfigurationError, Settings
from .relay import HomeRelay


def main() -> int:
    parser = ArgumentParser(description="Poll the cloud for IR commands and send them locally")
    parser.add_argument("--once", action="store_true", help="claim and execute one batch, then exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        logging.error("configuration error: %s", exc)
        return 2

    relay = HomeRelay(
        RelayCloud(
            settings.cloud_api_url,
            settings.relay_token,
            timeout=settings.request_timeout_seconds,
        ),
        IRController(
            settings.ir_controller_url,
            settings.ir_api_key,
            timeout=settings.request_timeout_seconds,
        ),
        settings,
    )
    if args.once:
        try:
            relay.run_once()
        except Exception as exc:  # noqa: BLE001 - one-shot CLI reports the failure
            logging.error("relay run failed: %s", exc)
            return 1
        return 0

    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    relay.run_forever(stop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
