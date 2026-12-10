"""Live preview for the exhibition screen.

The cloud recognition service already receives JPEG frames from the home
camera relay (:mod:`gesture_recognition.stream.websocket`).  This module reuses
the newest received frame and the newest landmarks to serve a browser preview on
``/preview`` of the same WebSocket server:

- no second camera read and no extra encoding unless a viewer is connected;
- at most ``PREVIEW_MAX_FPS`` frames per second, resized to
  ``PREVIEW_MAX_WIDTH`` and re-encoded at ``PREVIEW_JPEG_QUALITY``;
- hand landmarks are sent as numbers (not burned into the image) so the
  browser draws the skeleton on a canvas;
- the viewer token is a short-lived HMAC token carried in
  ``Sec-WebSocket-Protocol`` so it never appears in the URL or access logs.

Frames are never written to disk.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from typing import Any, Callable

from .domain.models import CapturedFrame, LandmarkFrame

logger = logging.getLogger(__name__)

PREVIEW_PATH = "/preview"
# ブラウザが Sec-WebSocket-Protocol で提示するサブプロトコル。トークンは
# 2 番目の候補として並べ、サーバーはこの値だけを返す（URL に鍵を置かない）。
PREVIEW_SUBPROTOCOL = "remo-preview.v1"
# トークン: v1.<exp Unix 秒>.<hex HMAC-SHA256>。ブラウザのサブプロトコル
# として有効な文字だけを使う。
_TOKEN_RE = re.compile(r"v1\.(\d{1,12})\.([0-9a-f]{64})")
# 時計ずれの許容。期限切れはほぼ即座に拒否する。
_EXPIRED_GRACE_SECONDS = 5
_CLOCK_SKEW_SECONDS = 120
_WAITING_STATUS_INTERVAL_SECONDS = 2.0
_HANDSHAKE_SLOT_TIMEOUT_SECONDS = 10.0


def encode_preview_jpeg(
    data: bytes, max_width: int, quality: int
) -> tuple[bytes, int, int]:
    """Resize one JPEG to at most ``max_width`` and re-encode it.

    OpenCV is imported lazily so unit tests that inject a fake encoder do not
    need the native dependencies.
    """
    import cv2  # noqa: PLC0415 - optional at import time

    image = cv2.imdecode(_np_frombuffer(data), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("preview frame is not a decodable JPEG")
    height, width = image.shape[:2]
    if width > max_width:
        scaled_height = max(1, round(height * max_width / width))
        image = cv2.resize(
            image, (max_width, scaled_height), interpolation=cv2.INTER_AREA
        )
    ok, encoded = cv2.imencode(
        ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
    )
    if not ok:
        raise ValueError("preview frame could not be encoded")
    height, width = image.shape[:2]
    return encoded.tobytes(), width, height


def _np_frombuffer(data: bytes) -> Any:
    import numpy as np  # noqa: PLC0415 - optional at import time

    return np.frombuffer(data, dtype=np.uint8)


class PreviewState:
    """Latest landmarks and detection, readable from the worker thread."""

    def __init__(self, *, max_motion_age_seconds: float = 3.0) -> None:
        if max_motion_age_seconds <= 0:
            raise ValueError("max_motion_age_seconds must be positive")
        self._lock = Lock()
        self._hands: list[dict[str, Any]] = []
        self._hands_sequence: int | None = None
        self._motion: dict[str, Any] | None = None
        self._motion_at: datetime | None = None
        self._max_motion_age_seconds = max_motion_age_seconds
        self._video: CapturedFrame | None = None

    def update_landmarks(
        self,
        frame: LandmarkFrame,
        *,
        sequence: int | None = None,
        video_frame: CapturedFrame | None = None,
    ) -> None:
        hands = [
            {
                "handedness": hand.handedness,
                "landmarks": [
                    {"x": round(point.x, 4), "y": round(point.y, 4)}
                    for point in hand.landmarks
                ],
            }
            for hand in frame.hands
        ]
        with self._lock:
            self._hands = hands
            self._hands_sequence = sequence
            # 骨格と組で配信する JPEG。認識が終わったフレームだけを残す。
            if video_frame is not None:
                self._video = video_frame

    def update_detection(
        self,
        motion_code: str,
        confidence: float,
        detected_at: datetime | None = None,
        *,
        sequence: int | None = None,
    ) -> None:
        timestamp = detected_at or datetime.now(timezone.utc)
        detected = timestamp.astimezone(timezone.utc)
        with self._lock:
            self._motion = {
                "code": motion_code,
                "confidence": round(confidence, 3),
                "detectedAt": detected.isoformat(),
                "seq": sequence,
            }
            self._motion_at = detected

    def recognized_frame(
        self, after_sequence: int
    ) -> tuple[CapturedFrame, list[dict[str, Any]], dict[str, Any] | None] | None:
        """Return the newest recognized JPEG together with its own landmarks.

        認識が取り込みに1枚遅れ続けても骨格を表示できるよう、配信は最新の
        受信フレームではなく、認識が終わったフレームを骨格と組で使う。
        認識済みのフレームが無い、または既に配信済みなら ``None``。

        判定は最後の検出から ``max_motion_age_seconds`` を過ぎたら ``None`` に
        する（映像と骨格は配信し続ける）。新しい判定は待たずに反映する。
        """
        now = datetime.now(timezone.utc)
        with self._lock:
            frame = self._video
            if frame is None or frame.sequence <= after_sequence:
                return None
            hands = (
                list(self._hands)
                if self._hands_sequence == frame.sequence
                else []
            )
            motion = None
            if self._motion is not None and self._motion_at is not None:
                age = (now - self._motion_at).total_seconds()
                if age <= self._max_motion_age_seconds:
                    motion = dict(self._motion)
            return frame, hands, motion


class PreviewHub:
    """Authentication, viewer accounting, and the shared encode loop."""

    def __init__(
        self,
        *,
        secret: str,
        max_fps: float = 5.0,
        max_width: int = 640,
        jpeg_quality: int = 65,
        max_viewers: int = 4,
        max_motion_age_seconds: float = 3.0,
        stale_after_seconds: float = 3.0,
        encoder: Callable[[bytes, int, int], tuple[bytes, int, int]] = encode_preview_jpeg,
    ) -> None:
        if not secret:
            raise ValueError("preview secret must not be empty")
        if max_fps <= 0:
            raise ValueError("max_fps must be positive")
        if max_width <= 0:
            raise ValueError("max_width must be positive")
        if not 1 <= jpeg_quality <= 100:
            raise ValueError("jpeg_quality must be between 1 and 100")
        if max_viewers <= 0:
            raise ValueError("max_viewers must be positive")
        if max_motion_age_seconds <= 0:
            raise ValueError("max_motion_age_seconds must be positive")
        if stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be positive")
        self.state = PreviewState(max_motion_age_seconds=max_motion_age_seconds)
        self._secret = secret
        self._max_fps = max_fps
        self._max_width = max_width
        self._jpeg_quality = jpeg_quality
        self._max_viewers = max_viewers
        self._stale_after_seconds = stale_after_seconds
        self._encoder = encoder
        self._source: Any | None = None
        self._viewers: dict[int, Any] = {}
        self._pending: dict[int, float] = {}
        self._broadcast: asyncio.Task[None] | None = None
        self._last_sequence = 0
        self._last_waiting_sent = 0.0

    def attach_source(self, source: Any) -> None:
        """Use ``source.read_latest`` without taking frames away from the worker."""
        self._source = source

    # Authentication -------------------------------------------------------
    def authorize(self, connection: Any, request: Any) -> tuple[int, str]:
        """Return ``(200, "")`` or ``(status, reason)`` for ``/preview``."""
        header = request.headers.get("Sec-WebSocket-Protocol", "")
        token = self._offered_token(header)
        if token is None or not self.verify_token(token):
            return 401, "invalid preview token"
        now = monotonic()
        key = id(connection)
        for pending_key, since in list(self._pending.items()):
            if now - since >= _HANDSHAKE_SLOT_TIMEOUT_SECONDS:
                self._pending.pop(pending_key, None)
        if len(self._viewers) + len(self._pending) >= self._max_viewers:
            return 429, "too many preview viewers"
        self._pending[key] = now
        return 200, ""

    @staticmethod
    def _offered_token(header: str) -> str | None:
        for part in header.split(","):
            candidate = part.strip()
            if _TOKEN_RE.fullmatch(candidate):
                return candidate
        return None

    def verify_token(self, token: str, now: float | None = None) -> bool:
        match = _TOKEN_RE.fullmatch(token)
        if match is None:
            return False
        exp_text, signature = match.group(1), match.group(2)
        expected = hmac.new(
            self._secret.encode("utf-8"),
            f"v1.{exp_text}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return False
        current = time.time() if now is None else now
        exp = int(exp_text)
        return current - _EXPIRED_GRACE_SECONDS <= exp <= current + _CLOCK_SKEW_SECONDS

    # Serving --------------------------------------------------------------
    @property
    def viewer_count(self) -> int:
        return len(self._viewers)

    async def handle(self, websocket: Any) -> None:
        key = id(websocket)
        self._pending.pop(key, None)
        self._viewers[key] = websocket
        logger.info("preview viewer connected viewers=%d", len(self._viewers))
        self._ensure_broadcast()
        try:
            await websocket.wait_closed()
        except Exception:  # noqa: BLE001 - 切断は視聴者数の管理だけ必要
            pass
        finally:
            self._viewers.pop(key, None)
            logger.info("preview viewer disconnected viewers=%d", len(self._viewers))

    def _ensure_broadcast(self) -> None:
        if self._broadcast is not None and not self._broadcast.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._broadcast = loop.create_task(self._broadcast_loop())

    async def _broadcast_loop(self) -> None:
        interval = 1.0 / self._max_fps
        try:
            while self._viewers:
                await asyncio.sleep(interval)
                if not self._viewers or self._source is None:
                    continue
                await self._broadcast_once()
        except asyncio.CancelledError:
            return
        finally:
            self._broadcast = None

    async def _broadcast_once(self) -> None:
        recognized = self.state.recognized_frame(self._last_sequence)
        if recognized is None:
            await self._send_waiting_if_stale()
            return
        frame, hands, motion = recognized
        self._last_sequence = frame.sequence
        try:
            data, width, height = await asyncio.to_thread(
                self._encoder, frame.data, self._max_width, self._jpeg_quality
            )
        except Exception as exc:  # noqa: BLE001 - 1 枚の失敗で配信を止めない
            logger.warning("preview frame could not be encoded error=%s", exc)
            return
        meta = json.dumps(
            {
                "type": "meta",
                "seq": frame.sequence,
                "capturedAt": frame.captured_at.astimezone(timezone.utc).isoformat(),
                "width": width,
                "height": height,
                "motion": motion,
                "hands": hands,
            },
            separators=(",", ":"),
        )
        await self._send_all(meta)
        await self._send_all(data)

    async def _send_waiting_if_stale(self) -> None:
        if self._source is None:
            return
        status = self._source.get_status()
        age = status.last_frame_age_seconds
        if age is not None and age < self._stale_after_seconds:
            return
        now = monotonic()
        if now - self._last_waiting_sent < _WAITING_STATUS_INTERVAL_SECONDS:
            return
        self._last_waiting_sent = now
        payload = json.dumps(
            {"type": "status", "state": "waiting"},
            separators=(",", ":"),
        )
        await self._send_all(payload)

    async def _send_all(self, payload: str | bytes) -> None:
        if not self._viewers:
            return
        results = await asyncio.gather(
            *(websocket.send(payload) for websocket in list(self._viewers.values())),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                logger.debug("preview send failed error=%s", result)
