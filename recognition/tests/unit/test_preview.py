"""ライブプレビュー（/preview）の認証・視聴者0の扱い・配信内容のテスト。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from gesture_recognition.domain.models import HandObservation, Landmark, LandmarkFrame
from gesture_recognition.preview import PREVIEW_PATH, PREVIEW_SUBPROTOCOL, PreviewHub
from gesture_recognition.stream.websocket import WebSocketFrameSource

JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)
SECRET = "shared-preview-secret"


def _token(secret: str = SECRET, *, ttl: int = 60, now: float | None = None) -> str:
    exp = int((now if now is not None else time.time()) + ttl)
    payload = f"v1.{exp}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{payload}.{signature}"


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _fixture(*, encoder=None):
    calls: list[bytes] = []

    def fake_encoder(data: bytes, width: int, quality: int) -> tuple[bytes, int, int]:
        calls.append(data)
        return b"\xff\xd8preview", width, 240

    hub = PreviewHub(secret=SECRET, encoder=encoder or fake_encoder, max_fps=20)
    source = WebSocketFrameSource(host="127.0.0.1", port=0, preview=hub)
    hub.attach_source(source)
    source.start()
    return source, hub, calls


@pytest.fixture
def preview_source():
    source, hub, calls = _fixture()
    try:
        yield source, hub, calls
    finally:
        source.stop()


def test_verify_token_accepts_only_fresh_signatures() -> None:
    hub = PreviewHub(secret=SECRET)
    now = 1_765_422_000.0
    assert hub.verify_token(_token(now=now), now=now)
    assert not hub.verify_token(_token(now=now, ttl=-60), now=now)
    assert not hub.verify_token(_token(secret="another-secret", now=now), now=now)
    assert not hub.verify_token("v1.1.not-hex", now=now)


def test_preview_requires_a_valid_token(preview_source) -> None:
    source, _, _ = preview_source
    url = f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}"
    with pytest.raises(InvalidStatus) as missing:
        with connect(url, subprotocols=[PREVIEW_SUBPROTOCOL], open_timeout=3):
            pass
    assert missing.value.response.status_code == 401
    with pytest.raises(InvalidStatus) as expired:
        with connect(
            url,
            subprotocols=[PREVIEW_SUBPROTOCOL, _token(ttl=-60)],
            open_timeout=3,
        ):
            pass
    assert expired.value.response.status_code == 401
    with pytest.raises(InvalidStatus) as wrong:
        with connect(
            url,
            subprotocols=[PREVIEW_SUBPROTOCOL, _token(secret="another-secret")],
            open_timeout=3,
        ):
            pass
    assert wrong.value.response.status_code == 401


def test_preview_does_not_encode_without_viewers(preview_source) -> None:
    source, _, calls = preview_source
    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)
    time.sleep(0.5)
    assert calls == [], "誰も見ていないのにフレームを再エンコードした"

def test_preview_streams_frame_and_landmarks(preview_source) -> None:
    source, hub, calls = preview_source
    hub.state.update_landmarks(
        LandmarkFrame(
            captured_at=datetime.now(timezone.utc),
            pose={},
            hands=(
                HandObservation(
                    handedness="Right",
                    landmarks=tuple(Landmark(0.1, 0.2) for _ in range(21)),
                ),
            ),
        )
    )
    hub.state.update_detection("POSE_RIGHT_HAND_UP", 0.93)

    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)

    with connect(
        f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}",
        subprotocols=[PREVIEW_SUBPROTOCOL, _token()],
        open_timeout=3,
    ) as viewer:
        meta_raw = viewer.recv(timeout=5)
        assert isinstance(meta_raw, str)
        meta = json.loads(meta_raw)
        assert meta["type"] == "meta"
        assert meta["width"] == 640
        assert meta["motion"]["code"] == "POSE_RIGHT_HAND_UP"
        assert meta["hands"][0]["handedness"] == "Right"
        assert len(meta["hands"][0]["landmarks"]) == 21
        frame = viewer.recv(timeout=5)
        assert isinstance(frame, bytes) and frame.startswith(b"\xff\xd8")
    assert calls, "視聴者がいるのにエンコードしなかった"


def test_preview_reports_waiting_without_frames(preview_source) -> None:
    source, _, calls = preview_source
    with connect(
        f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}",
        subprotocols=[PREVIEW_SUBPROTOCOL, _token()],
        open_timeout=3,
    ) as viewer:
        message = json.loads(viewer.recv(timeout=5))
        assert message == {"type": "status", "state": "waiting"}
    assert calls == []


def test_encode_preview_jpeg_resizes_to_max_width() -> None:
    cv2 = pytest.importorskip("cv2")
    numpy = pytest.importorskip("numpy")
    from gesture_recognition.preview import encode_preview_jpeg

    image = numpy.zeros((480, 1280, 3), dtype=numpy.uint8)
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok

    data, width, height = encode_preview_jpeg(buffer.tobytes(), 640, 65)

    assert data.startswith(b"\xff\xd8")
    assert width == 640
    assert height == 240
