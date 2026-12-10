"""ライブプレビュー（/preview）の認証・視聴者0の扱い・配信内容のテスト。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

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


def _recognize_latest(hub, source, *, hands: int = 0):
    """模擬の認識結果: 取り込み済みの最新フレームを認識済みにする。"""
    frame = source.read_latest()
    assert frame is not None
    hub.state.update_landmarks(
        LandmarkFrame(
            captured_at=datetime.now(timezone.utc),
            pose={},
            hands=tuple(
                HandObservation(
                    handedness="Left",
                    landmarks=tuple(Landmark(0.3, 0.4) for _ in range(21)),
                )
                for _ in range(hands)
            ),
        ),
        sequence=frame.sequence,
        video_frame=frame,
    )
    return frame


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
    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)
        received = source.read_latest()
        assert received is not None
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
            ),
            sequence=received.sequence,
            video_frame=received,
        )
        hub.state.update_detection(
            "POSE_RIGHT_HAND_UP", 0.93, sequence=received.sequence
        )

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


def test_preview_hides_landmarks_from_another_frame() -> None:
    from gesture_recognition.domain.models import CapturedFrame
    from gesture_recognition.preview import PreviewState

    state = PreviewState()
    frame = LandmarkFrame(
        captured_at=datetime.now(timezone.utc),
        pose={},
        hands=(
            HandObservation(
                handedness="Right",
                landmarks=tuple(Landmark(0.1, 0.2) for _ in range(21)),
            ),
        ),
    )
    state.update_landmarks(
        frame,
        sequence=1,
        video_frame=CapturedFrame(JPEG, datetime.now(timezone.utc), 1),
    )
    state.update_detection("POSE_RIGHT_HAND_UP", 0.93, sequence=1)

    paired = state.recognized_frame(0)
    assert paired is not None
    video, hands, motion = paired
    assert video.sequence == 1
    assert len(hands) == 1
    assert motion is not None and motion["seq"] == 1

    # 骨格だけが次のフレームへ進み、その映像がまだ無い場合は重ねない。
    state.update_landmarks(frame, sequence=2)
    stale = state.recognized_frame(0)
    assert stale is not None
    assert stale[1] == [], "別フレームの骨格を新しい映像に重ねない"


def test_preview_pairs_landmarks_with_the_recognized_frame_when_it_lags(
    preview_source,
) -> None:
    source, hub, _ = preview_source
    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        # フレーム1は認識済み。認識が1枚遅れて、取り込みだけフレーム2へ進む。
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)
        first = source.read_latest()
        assert first is not None
        hub.state.update_landmarks(
            LandmarkFrame(
                captured_at=datetime.now(timezone.utc),
                pose={},
                hands=(
                    HandObservation(
                        handedness="Left",
                        landmarks=tuple(Landmark(0.3, 0.4) for _ in range(21)),
                    ),
                ),
            ),
            sequence=first.sequence,
            video_frame=first,
        )
        ingest.send(JPEG)
        assert _wait_until(
            lambda: source.read_latest() is not None
            and source.read_latest().sequence == 2
        )

        with connect(
            f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}",
            subprotocols=[PREVIEW_SUBPROTOCOL, _token()],
            open_timeout=3,
        ) as viewer:
            # 最新の受信フレーム(2)ではなく、認識済みのフレーム(1)を骨格と組で配信する。
            message = json.loads(viewer.recv(timeout=5))
            assert message["type"] == "meta"
            assert message["seq"] == first.sequence
            assert len(message["hands"]) == 1, "認識が遅れても骨格を表示する"
            viewer.recv(timeout=5)  # 画像

            # 認識が追いついたら、そのフレームの骨格を付ける。
            second = source.read_latest()
            assert second is not None
            hub.state.update_landmarks(
                LandmarkFrame(
                    captured_at=datetime.now(timezone.utc),
                    pose={},
                    hands=(
                        HandObservation(
                            handedness="Left",
                            landmarks=tuple(Landmark(0.3, 0.4) for _ in range(21)),
                        ),
                    ),
                ),
                sequence=second.sequence,
                video_frame=second,
            )
            while True:
                message = json.loads(viewer.recv(timeout=5))
                if message["type"] != "meta":
                    continue
                if message["seq"] == second.sequence:
                    break
                viewer.recv(timeout=5)
            assert len(message["hands"]) == 1


def test_ingest_and_preview_stay_open_at_the_same_time(preview_source) -> None:
    source, hub, calls = preview_source
    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)
        _recognize_latest(hub, source)

        with connect(
            f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}",
            subprotocols=[PREVIEW_SUBPROTOCOL, _token()],
            open_timeout=3,
        ) as viewer:
            meta = json.loads(viewer.recv(timeout=5))
            assert meta["type"] == "meta"
            viewer.recv(timeout=5)

            # 視聴中も取り込みは開いたまま。新しいフレームが届く。
            ingest.send(JPEG)
            assert _wait_until(lambda: source.read_latest().sequence == 2)
            _recognize_latest(hub, source)
            message = json.loads(viewer.recv(timeout=5))
            while message["type"] != "meta":
                message = json.loads(viewer.recv(timeout=5))
            assert message["seq"] == 2
            viewer.recv(timeout=5)

        # 視聴が終わっても取り込みは続く。
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest().sequence == 3)
        _recognize_latest(hub, source)
    assert calls, "同時接続中にフレームを配信していない"


def _landmark_frame() -> LandmarkFrame:
    return LandmarkFrame(
        captured_at=datetime.now(timezone.utc),
        pose={},
        hands=(
            HandObservation(
                handedness="Right",
                landmarks=tuple(Landmark(0.1, 0.2) for _ in range(21)),
            ),
        ),
    )


def test_preview_state_hides_motion_after_max_age() -> None:
    from gesture_recognition.domain.models import CapturedFrame
    from gesture_recognition.preview import PreviewState

    state = PreviewState(max_motion_age_seconds=3.0)
    now = datetime.now(timezone.utc)
    video = CapturedFrame(JPEG, now, 1)
    state.update_landmarks(_landmark_frame(), sequence=1, video_frame=video)

    # 3秒以内の判定は返す。
    state.update_detection(
        "POSE_RIGHT_HAND_UP", 0.93, now - timedelta(seconds=1), sequence=1
    )
    paired = state.recognized_frame(0)
    assert paired is not None
    assert paired[2] is not None and paired[2]["code"] == "POSE_RIGHT_HAND_UP"

    # 3秒を過ぎた判定は消す。映像と骨格は配信し続ける。
    state.update_detection(
        "POSE_RIGHT_HAND_UP", 0.93, now - timedelta(seconds=3.5), sequence=1
    )
    stale = state.recognized_frame(0)
    assert stale is not None
    assert stale[2] is None, "古い判定が残っている"
    assert len(stale[1]) == 1, "判定が古いだけで骨格まで消した"

    # 新しい判定は待たずに返す。
    state.update_detection(
        "POSE_LEFT_HAND_UP", 0.8, now, sequence=2
    )
    fresh = state.recognized_frame(0)
    assert fresh is not None
    assert fresh[2] is not None and fresh[2]["code"] == "POSE_LEFT_HAND_UP"


def test_preview_broadcast_drops_stale_motion_but_keeps_frame(preview_source) -> None:
    source, hub, _ = preview_source
    with connect(
        f"ws://127.0.0.1:{source.port}/ws/frames", open_timeout=3
    ) as ingest:
        ingest.send(JPEG)
        assert _wait_until(lambda: source.read_latest() is not None)
        first = source.read_latest()
        assert first is not None
        # 10秒前の判定として入れる（既に保持時間を過ぎている）。
        hub.state.update_detection(
            "POSE_RIGHT_HAND_UP",
            0.93,
            datetime.now(timezone.utc) - timedelta(seconds=10),
            sequence=first.sequence,
        )
        hub.state.update_landmarks(
            _landmark_frame(), sequence=first.sequence, video_frame=first
        )

        with connect(
            f"ws://127.0.0.1:{source.port}{PREVIEW_PATH}",
            subprotocols=[PREVIEW_SUBPROTOCOL, _token()],
            open_timeout=3,
        ) as viewer:
            meta = json.loads(viewer.recv(timeout=5))
            assert meta["type"] == "meta"
            assert meta["seq"] == first.sequence
            assert meta["motion"] is None, "古い判定を配信した"
            assert len(meta["hands"]) == 1, "判定が古いだけで骨格まで消した"
            viewer.recv(timeout=5)  # 画像

            # 新しい判定は、次の認識済みフレームで待たずに出る。
            ingest.send(JPEG)
            assert _wait_until(lambda: source.read_latest().sequence == 2)
            second = source.read_latest()
            assert second is not None
            hub.state.update_detection(
                "POSE_LEFT_HAND_UP", 0.8, datetime.now(timezone.utc), sequence=second.sequence
            )
            hub.state.update_landmarks(
                _landmark_frame(), sequence=second.sequence, video_frame=second
            )
            while True:
                message = json.loads(viewer.recv(timeout=5))
                if message["type"] != "meta":
                    continue
                if message["seq"] == second.sequence:
                    break
                assert message["motion"] is None
                viewer.recv(timeout=5)
            assert message["motion"] is not None
            assert message["motion"]["code"] == "POSE_LEFT_HAND_UP"
