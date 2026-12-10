import json
from datetime import datetime, timezone
from http.client import IncompleteRead

import pytest

from gesture_recognition.config import (
    ConfigurationError,
    Settings,
    default_motions_api_url,
)
from gesture_recognition.domain.models import LandmarkFrame
from gesture_recognition.gestures.base import GestureDetection
from gesture_recognition.motion_settings import (
    MotionSettingsClient,
    MotionSettingsError,
    RefreshableMotionEngine,
    disabled_from_payload,
    fetch_disabled_or_fallback,
)


class FakeResponse:
    status = 200

    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class TruncatedResponse(FakeResponse):
    """A 200 response whose body ends before the declared length."""

    def __init__(self) -> None:
        super().__init__({})

    def read(self) -> bytes:
        raise IncompleteRead(b'{"motions": [')


class FakeEngine:
    def __init__(self, disabled: frozenset[str]) -> None:
        self.disabled = disabled
        self.updates = 0
        self.resets = 0

    def update(self, frame: LandmarkFrame) -> tuple[GestureDetection, ...]:
        self.updates += 1
        return ()

    def reset(self) -> None:
        self.resets += 1


def _payload(*enabled: str) -> dict:
    codes = (
        "POSE_RIGHT_HAND_UP",
        "POSE_LEFT_HAND_UP",
        "MOTION_SWIPE_RIGHT",
        "MOTION_SWIPE_LEFT",
        "MOTION_FINGER_SNAP",
        "MOTION_THUMBS_UP_MOVE_UP",
        "MOTION_THUMBS_DOWN_MOVE_DOWN",
        "MOTION_CLAP",
        "MOTION_OPEN_TO_FIST_DOWN",
        "MOTION_HAND_ROTATE_RIGHT",
        "MOTION_HAND_ROTATE_LEFT",
    )
    return {
        "motions": [
            {"code": code, "isEnabled": code in enabled} for code in codes
        ]
    }


def _frame() -> LandmarkFrame:
    return LandmarkFrame(datetime(2026, 8, 5, tzinfo=timezone.utc), {}, ())


class StubClient:
    def __init__(self, results: list[object]) -> None:
        self._results = results
        self.calls = 0

    def fetch_disabled(self) -> frozenset[str]:
        result = self._results[min(self.calls, len(self._results) - 1)]
        self.calls += 1
        if isinstance(result, Exception):
            raise result
        return result


def test_disabled_from_payload_marks_only_enabled_codes() -> None:
    disabled = disabled_from_payload(
        _payload("POSE_RIGHT_HAND_UP", "MOTION_CLAP")
    )

    assert "POSE_RIGHT_HAND_UP" not in disabled
    assert "MOTION_CLAP" not in disabled
    assert "MOTION_SWIPE_RIGHT" in disabled


def test_disabled_from_payload_rejects_bad_shapes() -> None:
    with pytest.raises(MotionSettingsError):
        disabled_from_payload([])
    with pytest.raises(MotionSettingsError):
        disabled_from_payload({"motions": "nope"})


def test_client_sends_api_key_and_parses_flags() -> None:
    requests = []

    def opener(request, timeout):
        requests.append((request, timeout))
        return FakeResponse(_payload("POSE_RIGHT_HAND_UP"))

    client = MotionSettingsClient(
        "http://go/internal/motions",
        api_key="shared-key",
        opener=opener,
    )
    disabled = client.fetch_disabled()

    request, timeout = requests[0]
    assert timeout == 3.0
    assert request.get_method() == "GET"
    assert request.get_header("X-api-key") == "shared-key"
    assert "POSE_RIGHT_HAND_UP" not in disabled


def test_client_raises_when_transport_fails() -> None:
    def opener(request, timeout):
        raise OSError("connection refused")

    client = MotionSettingsClient("http://go/internal/motions", opener=opener)

    with pytest.raises(MotionSettingsError):
        client.fetch_disabled()


def test_truncated_response_is_a_settings_error() -> None:
    def opener(request, timeout):
        return TruncatedResponse()

    client = MotionSettingsClient("http://go/internal/motions", opener=opener)

    with pytest.raises(MotionSettingsError):
        client.fetch_disabled()


def test_startup_falls_back_when_the_response_is_truncated() -> None:
    def opener(request, timeout):
        return TruncatedResponse()

    client = MotionSettingsClient("http://go/internal/motions", opener=opener)
    fallback = frozenset({"MOTION_CLAP"})

    assert fetch_disabled_or_fallback(client, fallback) == fallback


def test_refresh_recovers_after_a_truncated_response() -> None:
    calls = 0

    def opener(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            return TruncatedResponse()
        return FakeResponse(_payload("POSE_RIGHT_HAND_UP"))

    client = MotionSettingsClient("http://go/internal/motions", opener=opener)
    built: list[FakeEngine] = []

    def factory(disabled: frozenset[str]) -> FakeEngine:
        engine = FakeEngine(disabled)
        built.append(engine)
        return engine

    engine = RefreshableMotionEngine(
        factory=factory,
        disabled=frozenset(),
        client=client,
        refresh_seconds=30,
    )

    # 1周期目は読み取り中断で失敗し、設定は変わらない。
    assert engine.refresh_once() is False
    assert engine.disabled == frozenset()
    assert len(built) == 1

    # 2周期目は正常な応答で更新され、エンジンが差し替わる。
    assert engine.refresh_once() is True
    assert calls == 2
    assert len(built) == 2
    assert engine.disabled == disabled_from_payload(
        _payload("POSE_RIGHT_HAND_UP")
    )


def test_refresh_swaps_engine_only_when_the_set_changes() -> None:
    built: list[FakeEngine] = []

    def factory(disabled: frozenset[str]) -> FakeEngine:
        engine = FakeEngine(disabled)
        built.append(engine)
        return engine

    initial = frozenset({"MOTION_CLAP"})
    changed = frozenset({"MOTION_CLAP", "MOTION_SWIPE_RIGHT"})
    client = StubClient([initial, changed])
    engine = RefreshableMotionEngine(
        factory=factory,
        disabled=initial,
        client=client,
        refresh_seconds=30,
    )

    assert engine.refresh_once() is False
    assert engine.refresh_once() is True
    assert len(built) == 2
    assert engine.disabled == changed

    engine.update(_frame())
    assert built[0].updates == 0
    assert built[1].updates == 1


def test_refresh_keeps_engine_when_fetch_fails() -> None:
    built: list[frozenset[str]] = []

    def factory(disabled: frozenset[str]) -> FakeEngine:
        built.append(disabled)
        return FakeEngine(disabled)

    initial = frozenset({"MOTION_CLAP"})
    client = StubClient([MotionSettingsError("offline")])
    engine = RefreshableMotionEngine(
        factory=factory,
        disabled=initial,
        client=client,
        refresh_seconds=30,
    )

    assert engine.refresh_once() is False
    assert len(built) == 1
    assert engine.disabled == initial


def test_settings_derive_motions_url_from_detection_url() -> None:
    assert (
        default_motions_api_url("http://go:8080/internal/detections")
        == "http://go:8080/internal/motions"
    )
    assert default_motions_api_url("not a url") == ""

    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_SOURCE": "http://camera/stream",
            "GO_API_URL": "http://go:8080/internal/detections",
        }
    )
    assert settings.motions_api_url == "http://go:8080/internal/motions"
    assert settings.motion_settings_refresh_seconds == 30.0

    override = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_SOURCE": "http://camera/stream",
            "GO_API_URL": "http://go:8080/internal/detections",
            "MOTIONS_API_URL": "http://other/internal/motions",
        }
    )
    assert override.motions_api_url == "http://other/internal/motions"

    with pytest.raises(ConfigurationError):
        Settings.from_env(
            {
                "CAMERA_ID": "camera-1",
                "CAMERA_SOURCE": "http://camera/stream",
                "MOTION_SETTINGS_REFRESH_SECONDS": "-1",
            }
        )
