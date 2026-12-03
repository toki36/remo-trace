"""WebSocket input for cloud recognition: JPEG frames pushed by the home relay."""

from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from ..domain.models import CapturedFrame
from .latest import LatestFrameStore

logger = logging.getLogger(__name__)

FRAMES_PATH = "/ws/frames"
HEALTH_PATH = "/healthz"
DEFAULT_MAX_FRAME_BYTES = 2 * 1024 * 1024
# process_request で枠を取ったままハンドシェイクが失敗した場合に、枠を戻すまでの猶予。
# ハンドシェイクを予約したまま接続が来ない場合に、予約を解放するまでの猶予。
_DEFAULT_HANDSHAKE_TIMEOUT_SECONDS = 10.0
_STOP_POLL_SECONDS = 0.1


@dataclass(frozen=True, slots=True)
class WebSocketSourceStatus:
    """Observable state of the WebSocket frame input."""

    state: str
    host: str
    port: int
    connections: int
    frames_received: int
    rejected_connections: int
    last_frame_at: datetime | None
    last_frame_age_seconds: float | None
    last_error: str | None
    api_key_enabled: bool
    source_type: str = "websocket"

    def to_payload(self) -> dict[str, object]:
        return {
            "source_type": self.source_type,
            "state": self.state,
            "host": self.host,
            "port": self.port,
            "connections": self.connections,
            "frames_received": self.frames_received,
            "rejected_connections": self.rejected_connections,
            "last_frame_at": None if self.last_frame_at is None else self.last_frame_at.isoformat(),
            "last_frame_age_seconds": (
                None
                if self.last_frame_age_seconds is None
                else round(self.last_frame_age_seconds, 1)
            ),
            "last_error": self.last_error,
            "api_key_enabled": self.api_key_enabled,
        }


def _http_response(status: int, reason: str, body: bytes = b"") -> Response:
    return Response(
        status,
        reason,
        Headers([("Content-Type", "text/plain; charset=utf-8")]),
        body,
    )


class WebSocketFrameSource:
    """Receive JPEG frames over WebSocket and keep only the newest one.

    - 認証: ``X-API-Key`` が設定されていれば必須。空ならローカル用に無効。
    - 同時接続: 1 本だけ。2 本目は 429 で拒否する。
    - 遅いクライアント: 受信は最新 1 枚だけ保持し、古いフレームは捨てる。
    - ``GET /healthz`` は Cloud Run の起動プローブ用に 200 を返す。
    """

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8090,
        api_key: str = "",
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        stale_after_seconds: float = 3.0,
        handshake_timeout_seconds: float = _DEFAULT_HANDSHAKE_TIMEOUT_SECONDS,
    ) -> None:
        if not host:
            raise ValueError("host must not be empty")
        if not 0 <= port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if max_frame_bytes <= 0:
            raise ValueError("max_frame_bytes must be positive")
        if stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be positive")
        if handshake_timeout_seconds <= 0:
            raise ValueError("handshake_timeout_seconds must be positive")
        self._host = host
        self._port = port
        self._api_key = api_key
        self._max_frame_bytes = max_frame_bytes
        self._stale_after_seconds = stale_after_seconds
        self._handshake_timeout_seconds = handshake_timeout_seconds
        self._store = LatestFrameStore()
        self._ready = Event()
        self._stop = Event()
        self._thread: Thread | None = None
        self._start_error: BaseException | None = None
        self._conn_lock = Lock()
        # 同時接続の枠。_holder は予約または接続中の 1 本だけを指す。
        # 予約（ハンドシェイク中）と接続済みを分け、解放は枠の持ち主だけが行う。
        self._holder: int | None = None
        self._holder_since = 0.0
        self._holder_connected = False
        self._next_holder = 0
        self._handshake_slots: dict[int, int] = {}
        self._state = "stopped"
        self._bound_port = port
        self._frames_received = 0
        self._rejected_connections = 0
        self._last_frame_at: datetime | None = None
        self._last_error: str | None = None

    # FrameSource interface -------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._ready.clear()
        self._start_error = None
        self._state = "starting"
        self._thread = Thread(target=self._run, name="ws-frame-source", daemon=True)
        self._thread.start()
        if not self._ready.wait(10):
            self._state = "error"
            raise RuntimeError("websocket source did not start within 10 seconds")
        if self._start_error is not None:
            self._state = "error"
            raise RuntimeError(f"websocket source failed to start: {self._start_error}")

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=10)
        self._thread = None
        self._state = "stopped"

    def read_latest(self, after_sequence: int = 0) -> CapturedFrame | None:
        return self._store.read_latest(after_sequence=after_sequence)

    def get_status(self) -> WebSocketSourceStatus:
        now = datetime.now(timezone.utc)
        age = None
        if self._last_frame_at is not None:
            age = (now - self._last_frame_at).total_seconds()
        with self._conn_lock:
            connected = self._holder_connected
        return WebSocketSourceStatus(
            state=self._state,
            host=self._host,
            port=self._bound_port,
            connections=1 if connected else 0,
            frames_received=self._frames_received,
            rejected_connections=self._rejected_connections,
            last_frame_at=self._last_frame_at,
            last_frame_age_seconds=age,
            last_error=self._last_error,
            api_key_enabled=bool(self._api_key),
        )

    @property
    def port(self) -> int:
        """実際に待ち受けているポート（テスト用。port=0 のとき確定する）。"""
        return self._bound_port

    # server internals ------------------------------------------------------
    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException as exc:  # noqa: BLE001 - start() に理由を渡す
            self._start_error = exc
            self._state = "error"
            self._last_error = str(exc)
        finally:
            self._ready.set()

    async def _serve(self) -> None:
        try:
            async with serve(
                self._handle_connection,
                self._host,
                self._port,
                process_request=self._process_request,
                max_size=self._max_frame_bytes,
                max_queue=4,
                ping_interval=20,
                ping_timeout=20,
            ) as server:
                sockets = getattr(server, "sockets", None) or []
                if sockets:
                    self._bound_port = sockets[0].getsockname()[1]
                self._state = "listening"
                self._ready.set()
                while not self._stop.is_set():
                    await asyncio.sleep(_STOP_POLL_SECONDS)
        finally:
            with self._conn_lock:
                self._holder = None
                self._holder_connected = False
                self._handshake_slots.clear()

    def _process_request(self, connection: Any, request: Any) -> Response | None:
        path = request.path.split("?", 1)[0]
        if path == HEALTH_PATH:
            return _http_response(200, "OK", b"ok")
        if path != FRAMES_PATH:
            return _http_response(404, "Not Found", b"not found")

        if self._api_key:
            provided = request.headers.get("X-API-Key", "")
            if not hmac.compare_digest(provided, self._api_key):
                return _http_response(401, "Unauthorized", b"invalid API key")

        now = monotonic()
        with self._conn_lock:
            if self._holder is not None:
                if self._holder_connected:
                    # 接続中の枠は、経過時間にかかわらず占有したままにする。
                    return _http_response(
                        429, "Too Many Requests", b"only one connection is allowed"
                    )
                if now - self._holder_since < self._handshake_timeout_seconds:
                    # ハンドシェイク中の予約。完了するまで 2 本目を通さない。
                    return _http_response(
                        429, "Too Many Requests", b"only one connection is allowed"
                    )
                # 予約したままハンドシェイクが来なかった。枠を回収する。
                self._holder = None
            self._next_holder += 1
            token = self._next_holder
            self._holder = token
            self._holder_since = now
            self._holder_connected = False
            self._handshake_slots[id(connection)] = token
        return None

    async def _handle_connection(self, websocket: Any) -> None:
        peer = getattr(websocket, "remote_address", None)
        with self._conn_lock:
            token = self._handshake_slots.pop(id(websocket), None)
            owns_slot = token is not None and token == self._holder
            if owns_slot:
                self._holder_connected = True
        if not owns_slot:
            # 枠を取れていない接続（または上書きされた予約）は受け付けない。
            await websocket.close(code=1013, reason="another connection is active")
            return
        logger.info("websocket frame client connected peer=%s", peer)
        try:
            async for message in websocket:
                self._record_frame(message)
        except Exception as exc:  # noqa: BLE001 - 切断・プロトコルエラーを状態に残す
            self._last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("websocket frame client error peer=%s error=%s", peer, exc)
        finally:
            with self._conn_lock:
                # 自分の枠だけを解放する（別の接続の枠を消さない）。
                if token is not None and token == self._holder:
                    self._holder = None
                    self._holder_connected = False
            logger.info("websocket frame client disconnected peer=%s", peer)

    def _record_frame(self, message: Any) -> None:
        if not isinstance(message, (bytes, bytearray)):
            self._last_error = "frame must be binary JPEG data"
            return
        data = bytes(message)
        if not data:
            self._last_error = "empty frame"
            return
        if len(data) > self._max_frame_bytes:
            self._last_error = f"frame too large: {len(data)} bytes"
            return
        if not data.startswith(b"\xff\xd8"):
            self._last_error = "frame is not a JPEG"
            return
        captured_at = datetime.now(timezone.utc)
        self._store.put(data, captured_at)
        self._frames_received += 1
        self._last_frame_at = captured_at
