"""WebSocket input for cloud recognition: JPEG frames pushed by the home relay."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from ..domain.models import CapturedFrame
from ..preview import PREVIEW_PATH, PREVIEW_SUBPROTOCOL, PreviewHub
from .latest import LatestFrameStore

logger = logging.getLogger(__name__)

FRAMES_PATH = "/ws/frames"
HEALTH_PATH = "/healthz"
# 設計 §9-4。値は測定（#4）後に調整する。
DEFAULT_MAX_FRAME_BYTES = 300 * 1024
DEFAULT_MAX_WIDTH = 1280
DEFAULT_MAX_HEIGHT = 960
DEFAULT_MAX_FPS = 20.0
DEFAULT_IDLE_TIMEOUT_SECONDS = 10.0
DEFAULT_SESSION_SECONDS = 30 * 60
DEFAULT_KEY_CHECK_SECONDS = 60.0
CLOSE_IDLE_TIMEOUT = 4408
CLOSE_FRAME_REJECTED = 4413
CLOSE_AUTH_REVOKED = 4401
_KID_RE = re.compile(r"[a-z0-9]{1,16}")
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
    frames_dropped: int = 0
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
            "frames_dropped": self.frames_dropped,
        }


def _http_response(status: int, reason: str, body: bytes = b"") -> Response:
    return Response(
        status,
        reason,
        Headers([("Content-Type", "text/plain; charset=utf-8")]),
        body,
    )


def _select_subprotocol(connection: Any, offered: Any) -> str | None:
    """Return the preview subprotocol only when the client offered it."""
    for protocol in offered:
        if protocol == PREVIEW_SUBPROTOCOL:
            return PREVIEW_SUBPROTOCOL
    return None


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
        keys_file: str = "",
        allow_legacy_key: bool = False,
        key_check_seconds: float = DEFAULT_KEY_CHECK_SECONDS,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
        max_width: int = DEFAULT_MAX_WIDTH,
        max_height: int = DEFAULT_MAX_HEIGHT,
        max_fps: float = DEFAULT_MAX_FPS,
        idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        session_seconds: float = DEFAULT_SESSION_SECONDS,
        stale_after_seconds: float = 3.0,
        handshake_timeout_seconds: float = _DEFAULT_HANDSHAKE_TIMEOUT_SECONDS,
        preview: PreviewHub | None = None,
    ) -> None:
        if not host:
            raise ValueError("host must not be empty")
        if not 0 <= port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if max_frame_bytes <= 0:
            raise ValueError("max_frame_bytes must be positive")
        if key_check_seconds <= 0:
            raise ValueError("key_check_seconds must be positive")
        if max_width <= 0 or max_height <= 0:
            raise ValueError("max_width and max_height must be positive")
        if max_fps <= 0:
            raise ValueError("max_fps must be positive")
        if idle_timeout_seconds <= 0:
            raise ValueError("idle_timeout_seconds must be positive")
        if session_seconds <= 0:
            raise ValueError("session_seconds must be positive")
        if stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be positive")
        if handshake_timeout_seconds <= 0:
            raise ValueError("handshake_timeout_seconds must be positive")
        self._host = host
        self._port = port
        self._api_key = api_key
        self._keys_file = keys_file
        self._allow_legacy_key = allow_legacy_key
        self._key_check_seconds = key_check_seconds
        self._max_frame_bytes = max_frame_bytes
        self._max_width = max_width
        self._max_height = max_height
        self._max_fps = max_fps
        self._idle_timeout_seconds = idle_timeout_seconds
        self._session_seconds = session_seconds
        self._stale_after_seconds = stale_after_seconds
        self._handshake_timeout_seconds = handshake_timeout_seconds
        self._preview = preview
        self._preview_slots: dict[int, None] = {}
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
        self._auth_kids: dict[int, str] = {}
        self._state = "stopped"
        self._bound_port = port
        self._frames_received = 0
        self._frames_dropped = 0
        self._rejected_connections = 0
        self._last_frame_monotonic = 0.0
        self._rate_window_start = 0.0
        self._rate_window_count = 0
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
            frames_dropped=self._frames_dropped,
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
                # 上限超過は 4413 で閉じたいため、受信後に自分で長さを検査する。
                # メモリを守るため、ライブラリ側の上限は 2 倍（600KB）にしておく
                # （2 倍を超えるものはライブラリが 1009 で閉じる）。
                max_size=self._max_frame_bytes * 2,
                max_queue=4,
                ping_interval=20,
                ping_timeout=20,
                # プレビューはこのサブプロトコルだけを返す。トークンはクライアントが
                # 2 番目に提示するが、サーバーは選ばない（URL に鍵を置かない）。
                # 中継の /ws/frames はサブプロトコルを提示しないので、その場合は
                # 何も選ばない（サーバー側の「missing subprotocol」を避ける）。
                subprotocols=[PREVIEW_SUBPROTOCOL],
                select_subprotocol=_select_subprotocol,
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
                self._preview_slots.clear()

    def _process_request(self, connection: Any, request: Any) -> Response | None:
        path = request.path.split("?", 1)[0]
        if path == HEALTH_PATH:
            return _http_response(200, "OK", b"ok")
        if path == PREVIEW_PATH:
            if self._preview is None:
                return _http_response(404, "Not Found", b"preview is disabled")
            status, reason = self._preview.authorize(connection, request)
            if status != 200:
                label = "Unauthorized" if status == 401 else "Too Many Requests"
                return _http_response(status, label, reason.encode("utf-8"))
            self._preview_slots[id(connection)] = None
            return None
        if path != FRAMES_PATH:
            return _http_response(404, "Not Found", b"not found")

        allowed, auth_kid = self._authenticate(request)
        if not allowed:
            return _http_response(401, "Unauthorized", b"invalid credentials")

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
            self._auth_kids[id(connection)] = auth_kid
        return None

    async def _handle_connection(self, websocket: Any) -> None:
        missing = object()
        if (
            self._preview is not None
            and self._preview_slots.pop(id(websocket), missing) is not missing
        ):
            await self._preview.handle(websocket)
            return
        peer = getattr(websocket, "remote_address", None)
        with self._conn_lock:
            token = self._handshake_slots.pop(id(websocket), None)
            auth_kid = self._auth_kids.pop(id(websocket), None)
            owns_slot = token is not None and token == self._holder
            if owns_slot:
                self._holder_connected = True
        if not owns_slot:
            # 枠を取れていない接続（または上書きされた予約）は受け付けない。
            await websocket.close(code=1013, reason="another connection is active")
            return
        logger.info("websocket frame client connected peer=%s", peer)
        self._last_frame_monotonic = monotonic()
        watchdog = asyncio.create_task(self._watch_connection(websocket, auth_kid))
        try:
            async for message in websocket:
                rejected = self._record_frame(message)
                if rejected is not None:
                    await websocket.close(code=rejected, reason="frame rejected")
                    break
        except Exception as exc:  # noqa: BLE001 - 切断・プロトコルエラーを状態に残す
            self._last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("websocket frame client error peer=%s error=%s", peer, exc)
        finally:
            watchdog.cancel()
            with self._conn_lock:
                # 自分の枠だけを解放する（別の接続の枠を消さない）。
                if token is not None and token == self._holder:
                    self._holder = None
                    self._holder_connected = False
            logger.info("websocket frame client disconnected peer=%s", peer)

    async def _watch_connection(self, websocket: Any, auth_kid: str | None) -> None:
        """無通信（idle）・セッション最長・60秒ごとの鍵の失効を監視して閉じる。"""
        started = monotonic()
        last_key_check = started
        try:
            while True:
                await asyncio.sleep(0.2)
                now = monotonic()
                if now - started >= self._session_seconds:
                    await websocket.close(code=1000, reason="session limit")
                    return
                if now - self._last_frame_monotonic >= self._idle_timeout_seconds:
                    self._last_error = "no frames (idle timeout)"
                    await websocket.close(code=CLOSE_IDLE_TIMEOUT, reason="idle timeout")
                    return
                if (
                    auth_kid is not None
                    and now - last_key_check >= self._key_check_seconds
                ):
                    last_key_check = now
                    if auth_kid not in self._load_keys():
                        self._last_error = "token revoked or key list unavailable"
                        await websocket.close(
                            code=CLOSE_AUTH_REVOKED, reason="token no longer valid"
                        )
                        return
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 - 切断済みなら何もしない
            return

    def _authenticate(self, request: Any) -> tuple[bool, str | None]:
        """Bearer の HMAC トークンを受け付ける。移行期間だけ旧 X-API-Key も許す。"""
        authorization = request.headers.get("Authorization", "")
        if authorization:
            kid = self._verify_bearer(authorization)
            if kid is not None:
                return True, kid
            # v1 が無効でも、段階1として旧鍵が一致すれば受け付ける（#④ で廃止）。
        if self._api_key:
            if self._allow_legacy_key:
                provided = request.headers.get("X-API-Key", "")
                if hmac.compare_digest(provided, self._api_key):
                    return True, None
            # api_key が設定されているのに旧鍵を許可しないなら、旧鍵では通さない。
            return False, None
        if self._keys_file:
            # 鍵ファイルを使う構成では、ヘッダーなしの接続を通さない（fail closed）。
            return False, None
        if authorization:
            return False, None
        return True, None

    def _load_keys(self) -> dict[str, str]:
        """鍵一覧 {kid: secret} を毎回ファイルから読む。異常時は 0 件（fail closed）。"""
        if not self._keys_file:
            return {}
        try:
            raw = Path(self._keys_file).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            logger.error("recognition key list unavailable; failing closed")
            return {}
        if not isinstance(data, dict):
            logger.error("recognition key list is not an object; failing closed")
            return {}
        keys: dict[str, str] = {}
        for kid, secret in data.items():
            if (
                isinstance(kid, str)
                and _KID_RE.fullmatch(kid)
                and isinstance(secret, str)
                and secret
            ):
                keys[kid] = secret
        return keys

    def _verify_bearer(self, authorization: str) -> str | None:
        """v1.<kid>.<exp>.<sig> を検証し、kid を返す。無効なら None。"""
        if not authorization.startswith("Bearer "):
            return None
        parts = authorization[len("Bearer ") :].strip().split(".")
        if len(parts) != 4 or parts[0] != "v1":
            return None
        kid, exp_text, signature = parts[1], parts[2], parts[3]
        if not _KID_RE.fullmatch(kid) or not exp_text.isdigit():
            return None
        secret = self._load_keys().get(kid)
        if not secret:
            return None
        signed = f"v1.{kid}.{exp_text}".encode("ascii")
        expected = hmac.new(
            secret.encode("utf-8"), signed, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature.lower()):
            return None
        exp = int(exp_text)
        now = int(time.time())
        if exp < now - 60 or exp > now + 300 + 60:
            return None
        return kid

    def _rate_limited(self, now: float) -> bool:
        if now - self._rate_window_start >= 1.0:
            self._rate_window_start = now
            self._rate_window_count = 0
        if self._rate_window_count >= self._max_fps:
            self._frames_dropped += 1
            self._last_error = "frame rate exceeded"
            return True
        self._rate_window_count += 1
        return False

    def _record_frame(self, message: Any) -> int | None:
        """受信した 1 メッセージを検査する。閉じる場合は close code を返す。"""
        if not isinstance(message, (bytes, bytearray)):
            self._last_error = "frame must be binary JPEG data"
            return None
        data = bytes(message)
        if not data:
            self._last_error = "empty frame"
            return None
        if len(data) > self._max_frame_bytes:
            self._last_error = f"frame too large: {len(data)} bytes"
            return CLOSE_FRAME_REJECTED
        now = monotonic()
        # レート超過は、寸法のヘッダー走査より前に捨てる。
        if self._rate_limited(now):
            return None
        if not data.startswith(b"\xff\xd8"):
            self._last_error = "frame is not a JPEG"
            return None
        dimensions = _jpeg_dimensions(data)
        if dimensions is None:
            # 寸法が分からない画像は保存・復号に渡さない（設計 §9-4）。
            self._last_error = "JPEG dimensions not found"
            return None
        width, height = dimensions
        if width <= 0 or height <= 0:
            self._last_error = f"invalid frame dimensions: {width}x{height}"
            return CLOSE_FRAME_REJECTED
        if width > self._max_width or height > self._max_height:
            self._last_error = f"frame dimensions too large: {width}x{height}"
            return CLOSE_FRAME_REJECTED
        captured_at = datetime.now(timezone.utc)
        self._store.put(data, captured_at)
        self._frames_received += 1
        self._last_frame_at = captured_at
        self._last_frame_monotonic = now
        return None


# JPEG の SOF マーカー（C0-CF。C4/C8/CC は画像サイズを持たない）。
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """JPEG のヘッダーから (幅, 高さ) を読む。復号しない。"""
    index = 2
    length = len(data)
    while index + 4 <= length:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        index += 2
        if marker == 0xFF:
            index -= 1
            continue
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > length:
            return None
        segment_length = int.from_bytes(data[index : index + 2], "big")
        if segment_length < 2:
            return None
        if marker in _SOF_MARKERS:
            if segment_length < 7 or index + 7 > length:
                return None
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            return width, height
        index += segment_length
    return None
