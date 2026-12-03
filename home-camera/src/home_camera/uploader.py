"""Authenticated WebSocket upload of JPEG frames."""

from __future__ import annotations

import time

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import ClientConnection, connect


class CloudError(Exception):
    """The cloud recognition connection failed."""


class WebSocketSender:
    """One WebSocket connection to the recognition service.

    Each binary message is exactly one JPEG frame. The client never stores a
    frame on disk and ignores messages from the server.
    """

    def __init__(
        self,
        url: str,
        api_key: str,
        *,
        open_timeout_seconds: float = 5.0,
        close_timeout_seconds: float = 3.0,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._open_timeout = open_timeout_seconds
        self._close_timeout = close_timeout_seconds
        self._connection: ClientConnection | None = None

    def connect(self) -> None:
        try:
            self._connection = connect(
                self._url,
                additional_headers={"X-API-Key": self._api_key},
                open_timeout=self._open_timeout,
                close_timeout=self._close_timeout,
                ping_interval=20,
                ping_timeout=20,
                max_size=None,
                compression=None,
            )
        except (OSError, WebSocketException, TimeoutError) as exc:
            raise CloudError(str(exc)) from exc

    def send(self, jpeg: bytes) -> None:
        if self._connection is None:
            raise CloudError("not connected")
        try:
            self._connection.send(jpeg)
        except (ConnectionClosed, OSError, WebSocketException) as exc:
            raise CloudError(str(exc)) from exc

    def ping(self, timeout_seconds: float = 2.0) -> float | None:
        """Measure one WebSocket ping round trip, or None on timeout/error."""
        if self._connection is None:
            return None
        started = time.perf_counter()
        try:
            waiter = self._connection.ping()
            if not waiter.wait(timeout_seconds):
                return None
        except (ConnectionClosed, OSError, WebSocketException):
            return None
        return time.perf_counter() - started

    def close(self) -> None:
        if self._connection is None:
            return
        try:
            self._connection.close()
        except (OSError, WebSocketException):
            pass
        finally:
            self._connection = None

    @property
    def connected(self) -> bool:
        return self._connection is not None
