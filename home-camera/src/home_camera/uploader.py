"""Authenticated WebSocket upload of JPEG frames."""

from __future__ import annotations

import hashlib
import hmac
import time

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import ClientConnection, connect


class CloudError(Exception):
    """The cloud recognition connection failed."""


def _now() -> float:
    return time.time()


class WebSocketSender:
    """One WebSocket connection to the recognition service.

    Each binary message is exactly one JPEG frame. The client never stores a
    frame on disk and ignores messages from the server.
    """

    def __init__(
        self,
        url: str,
        api_key: str = "",
        *,
        token_kid: str | None = None,
        token_secret: str | None = None,
        open_timeout_seconds: float = 5.0,
        close_timeout_seconds: float = 3.0,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._token_kid = token_kid
        self._token_secret = token_secret
        self._token_value: str | None = None
        self._token_exp = 0
        self._open_timeout = open_timeout_seconds
        self._close_timeout = close_timeout_seconds
        self._connection: ClientConnection | None = None

    def _authorization(self) -> str | None:
        """5分期限の HMAC トークンを返す。期限の1分前を切ったら作り直す。"""
        if not self._token_kid:
            return None
        now = int(_now())
        if self._token_value is not None and self._token_exp - now > 60:
            return f"Bearer {self._token_value}"
        exp = now + 300
        signed = f"v1.{self._token_kid}.{exp}".encode("ascii")
        signature = hmac.new(
            (self._token_secret or "").encode("utf-8"),
            signed,
            hashlib.sha256,
        ).hexdigest()
        self._token_exp = exp
        self._token_value = f"v1.{self._token_kid}.{exp}.{signature}"
        return f"Bearer {self._token_value}"

    def connect(self) -> None:
        headers: dict[str, str] = {}
        authorization = self._authorization()
        if authorization is not None:
            headers["Authorization"] = authorization
        else:
            headers["X-API-Key"] = self._api_key
        try:
            self._connection = connect(
                self._url,
                additional_headers=headers,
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
