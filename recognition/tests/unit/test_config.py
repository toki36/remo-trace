from dataclasses import fields
from pathlib import Path

import pytest

from gesture_recognition.config import ConfigurationError, Settings

EXAMPLE_ENV = Path(__file__).resolve().parents[2] / ".env.example"


def test_settings_load_required_values() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_SOURCE": "http://camera/stream",
            "GO_API_URL": "http://go/internal/detections",
        }
    )

    assert settings.camera_id == "camera-1"
    assert settings.camera_source == "http://camera/stream"
    assert settings.camera_api_key == ""
    assert settings.go_api_url == "http://go/internal/detections"
    assert settings.detection_min_confidence == 0.5
    assert settings.webcam_index is None
    assert settings.webcam_profile == "micon"
    assert settings.webcam_fps == 15.0
    assert settings.webcam_jpeg_quality == 80
    assert settings.reconnect_initial_seconds == 1.0
    assert settings.frame_poll_interval_seconds == 0.001
    assert settings.pose_model_path == "models/pose_landmarker_full.task"
    assert settings.hand_model_path == "models/hand_landmarker.task"
    assert settings.camera_stale_after_seconds == 3.0
    assert settings.motion_samples_path == "models/motion_samples.json"
    assert settings.target_fps == 15.0
    assert settings.window_frames == 30
    assert settings.inference_stride_frames == 3
    assert settings.ema_alpha == 0.4
    assert settings.landmark_visibility == 0.5
    assert settings.knn_k == 3
    assert settings.confirmation_count == 2
    assert settings.recognition_cooldown_seconds == 1.0


def test_settings_load_temporal_recognition_overrides() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_SOURCE": "http://camera/stream",
            "TARGET_FPS": "12",
            "WINDOW_FRAMES": "24",
            "INFERENCE_STRIDE_FRAMES": "2",
            "EMA_ALPHA": "0.25",
            "LANDMARK_VISIBILITY": "0.6",
            "KNN_K": "5",
            "CONFIRMATION_COUNT": "3",
            "RECOGNITION_COOLDOWN_SECONDS": "1.5",
            "RECOGNITION_RESET_GAP_SECONDS": "0.9",
            "DETECTION_MIN_CONFIDENCE": "0.65",
            "MOTION_SAMPLES_PATH": "custom/templates.json",
            "CAMERA_STALE_AFTER_SECONDS": "4.5",
        }
    )

    assert settings.target_fps == 12.0
    assert settings.window_frames == 24
    assert settings.inference_stride_frames == 2
    assert settings.ema_alpha == 0.25
    assert settings.landmark_visibility == 0.6
    assert settings.knn_k == 5
    assert settings.confirmation_count == 3
    assert settings.recognition_cooldown_seconds == 1.5
    assert settings.recognition_reset_gap_seconds == 0.9
    assert settings.detection_min_confidence == 0.65
    assert settings.motion_samples_path == "custom/templates.json"
    assert settings.camera_stale_after_seconds == 4.5


def test_settings_load_local_webcam_configuration() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_WEBCAM_INDEX": "2",
            "CAMERA_WEBCAM_PROFILE": "micon",
            "CAMERA_WEBCAM_FPS": "12",
            "CAMERA_WEBCAM_JPEG_QUALITY": "70",
        }
    )

    assert settings.camera_source is None
    assert settings.webcam_index == 2
    assert settings.webcam_profile == "micon"
    assert settings.webcam_fps == 12.0
    assert settings.webcam_jpeg_quality == 70


def test_settings_reject_missing_camera_input() -> None:
    with pytest.raises(
        ConfigurationError,
        match="CAMERA_SOURCE is required unless CAMERA_WEBCAM_INDEX is set",
    ):
        Settings.from_env({"CAMERA_ID": "camera-1"})


def test_settings_reject_invalid_webcam_values() -> None:
    base = {"CAMERA_ID": "camera-1", "CAMERA_WEBCAM_INDEX": "0"}
    for key, value in (
        ("CAMERA_WEBCAM_INDEX", "-1"),
        ("CAMERA_WEBCAM_FPS", "0"),
        ("CAMERA_WEBCAM_JPEG_QUALITY", "101"),
        ("CAMERA_WEBCAM_PROFILE", "unknown"),
    ):
        with pytest.raises(ConfigurationError):
            Settings.from_env({**base, key: value})


def test_settings_reject_invalid_temporal_values() -> None:
    base = {
        "CAMERA_ID": "camera-1",
        "CAMERA_SOURCE": "http://camera/stream",
    }
    for key, value in (
        ("WINDOW_FRAMES", "0"),
        ("INFERENCE_STRIDE_FRAMES", "0"),
        ("EMA_ALPHA", "0"),
        ("LANDMARK_VISIBILITY", "1.1"),
        ("KNN_K", "0"),
        ("CONFIRMATION_COUNT", "0"),
        ("CAMERA_STALE_AFTER_SECONDS", "0"),
        ("DETECTION_MIN_CONFIDENCE", "-0.1"),
        ("DETECTION_MIN_CONFIDENCE", "1.1"),
    ):
        values = {**base, key: value}
        try:
            Settings.from_env(values)
        except ConfigurationError:
            continue
        raise AssertionError(f"{key} should reject {value}")


def test_settings_reject_missing_camera_id() -> None:
    with pytest.raises(ConfigurationError, match="CAMERA_ID is required"):
        Settings.from_env({"CAMERA_SOURCE": "http://camera/stream"})


def test_settings_reject_invalid_reconnect_range() -> None:
    with pytest.raises(ConfigurationError, match="greater than or equal"):
        Settings.from_env(
            {
                "CAMERA_ID": "camera-1",
                "CAMERA_SOURCE": "http://camera/stream",
                "RECONNECT_INITIAL_SECONDS": "5",
                "RECONNECT_MAX_SECONDS": "1",
            }
        )


def test_settings_load_camera_api_key() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "CAMERA_SOURCE": "http://camera/stream",
            "CAMERA_API_KEY": "  secret-key  ",
        }
    )

    assert settings.camera_api_key == "secret-key"


def _read_example_values() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in EXAMPLE_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        values[key.strip()] = raw.strip()
    return values


def test_env_example_numeric_values_match_code_defaults() -> None:
    defaults = {field.name: field.default for field in fields(Settings)}
    mismatches: dict[str, tuple[str, float | int]] = {}
    for key, raw in _read_example_values().items():
        if not raw:
            continue
        default = defaults.get(key.lower())
        if isinstance(default, bool) or not isinstance(default, (int, float)):
            continue
        try:
            value = float(raw) if isinstance(default, float) else int(raw)
        except ValueError:
            continue
        if value != default:
            mismatches[key] = (raw, default)
    assert mismatches == {}


def test_settings_support_websocket_input_without_camera_source() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "INPUT_MODE": "websocket",
            "WS_HOST": "127.0.0.1",
            "WS_PORT": "8091",
            "WS_API_KEY": "secret",
            "WS_MAX_FRAME_BYTES": "1048576",
        }
    )

    assert settings.input_mode == "websocket"
    assert settings.camera_source is None
    assert settings.websocket_host == "127.0.0.1"
    assert settings.websocket_port == 8091
    assert settings.websocket_api_key == "secret"
    assert settings.websocket_max_frame_bytes == 1048576


def test_settings_reject_unknown_input_mode() -> None:
    with pytest.raises(ConfigurationError):
        Settings.from_env({"CAMERA_ID": "camera-1", "INPUT_MODE": "rtsp"})


def test_settings_still_require_camera_source_in_camera_mode() -> None:
    with pytest.raises(ConfigurationError):
        Settings.from_env({"CAMERA_ID": "camera-1", "INPUT_MODE": "camera"})


def test_settings_preview_is_disabled_by_default() -> None:
    settings = Settings.from_env({"CAMERA_ID": "camera-1", "CAMERA_SOURCE": "http://camera/stream"})
    assert settings.preview_enabled is False
    assert settings.preview_max_fps == 5.0
    assert settings.preview_max_width == 640
    assert settings.preview_jpeg_quality == 65
    assert settings.preview_max_viewers == 4
    assert settings.preview_max_motion_age_seconds == 3.0


def test_settings_preview_requires_websocket_input_and_key() -> None:
    with pytest.raises(ConfigurationError, match="PREVIEW_ENABLED"):
        Settings.from_env(
            {"CAMERA_ID": "camera-1", "CAMERA_SOURCE": "http://camera/stream", "PREVIEW_ENABLED": "true"}
        )
    with pytest.raises(ConfigurationError, match="GO_API_KEY"):
        Settings.from_env(
            {"CAMERA_ID": "camera-1", "INPUT_MODE": "websocket", "PREVIEW_ENABLED": "true"}
        )


def test_settings_preview_values() -> None:
    settings = Settings.from_env(
        {
            "CAMERA_ID": "camera-1",
            "INPUT_MODE": "websocket",
            "PREVIEW_ENABLED": "true",
            "GO_API_KEY": "shared-preview-secret",
            "PREVIEW_MAX_FPS": "4",
            "PREVIEW_MAX_WIDTH": "480",
            "PREVIEW_JPEG_QUALITY": "60",
            "PREVIEW_MAX_VIEWERS": "2",
            "PREVIEW_MAX_MOTION_AGE_SECONDS": "1.5",
        }
    )
    assert settings.preview_enabled is True
    assert settings.preview_max_fps == 4.0
    assert settings.preview_max_width == 480
    assert settings.preview_jpeg_quality == 60
    assert settings.preview_max_viewers == 2
    assert settings.preview_max_motion_age_seconds == 1.5


def test_settings_preview_motion_age_must_be_positive() -> None:
    with pytest.raises(ConfigurationError, match="PREVIEW_MAX_MOTION_AGE_SECONDS"):
        Settings.from_env(
            {
                "CAMERA_ID": "camera-1",
                "INPUT_MODE": "websocket",
                "PREVIEW_ENABLED": "true",
                "GO_API_KEY": "shared-preview-secret",
                "PREVIEW_MAX_MOTION_AGE_SECONDS": "0",
            }
        )
