"""Process-wide logging setup."""

from __future__ import annotations

import logging


def configure_logging(level: str = "INFO") -> None:
    """Configure concise logs for local runs and container output."""

    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logging.basicConfig(
        level=root_logger.level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # websockets は DEBUG でフレームのバイト列・ハンドシェイクのヘッダー
    # （X-API-Key を含む）を出す。アプリ全体が DEBUG でも、このライブラリの
    # ログは INFO 以上に固定して、映像と鍵を出さない。
    logging.getLogger("websockets").setLevel(logging.INFO)
