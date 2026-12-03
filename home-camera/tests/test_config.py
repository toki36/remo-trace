import pytest

from home_camera.config import ConfigurationError, Settings


def set_required(monkeypatch):
    monkeypatch.setenv("CAMERA_URL", "http://camera.local/stream")
    monkeypatch.setenv("CLOUD_WS_URL", "wss://recognition.example/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "secret-key")


def test_loads_required_values_and_defaults(monkeypatch):
    set_required(monkeypatch)
    settings = Settings.from_env()

    assert settings.camera_url == "http://camera.local/stream"
    assert settings.cloud_ws_url == "wss://recognition.example/ws/frames"
    assert settings.cloud_api_key == "secret-key"
    assert settings.target_fps == 15.0
    assert settings.min_fps == 1.0
    assert settings.send_queue_size == 1
    assert (settings.max_width, settings.max_height) == (640, 480)
    assert settings.jpeg_quality == 70
    assert settings.camera_username is None


def test_missing_api_key_fails(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.delenv("CLOUD_API_KEY")

    with pytest.raises(ConfigurationError, match="CLOUD_API_KEY"):
        Settings.from_env()


def test_missing_camera_url_fails(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.delenv("CAMERA_URL")

    with pytest.raises(ConfigurationError, match="CAMERA_URL"):
        Settings.from_env()


def test_rejects_wrong_scheme(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("CLOUD_WS_URL", "https://recognition.example/ws/frames")

    with pytest.raises(ConfigurationError, match="CLOUD_WS_URL"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("TARGET_FPS", "0", "TARGET_FPS"),
        ("TARGET_FPS", "31", "TARGET_FPS"),
        ("MAX_WIDTH", "8", "MAX_WIDTH"),
        ("JPEG_QUALITY", "96", "JPEG_QUALITY"),
        ("BACKOFF_INITIAL_SECONDS", "0", "BACKOFF_INITIAL_SECONDS"),
        ("BACKOFF_MAX_SECONDS", "0.5", "BACKOFF_MAX_SECONDS"),
        ("LOG_INTERVAL_SECONDS", "0", "LOG_INTERVAL_SECONDS"),
        ("TARGET_FPS", "abc", "TARGET_FPS"),
        ("MIN_FPS", "0", "MIN_FPS"),
        ("MIN_FPS", "16", "MIN_FPS"),
        ("SEND_QUEUE_SIZE", "0", "SEND_QUEUE_SIZE"),
        ("SEND_QUEUE_SIZE", "11", "SEND_QUEUE_SIZE"),
    ],
)
def test_rejects_invalid_numbers(monkeypatch, name, value, message):
    set_required(monkeypatch)
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=message):
        Settings.from_env()


def test_camera_credentials_must_be_paired(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("CAMERA_USERNAME", "user")

    with pytest.raises(ConfigurationError, match="CAMERA_USERNAME"):
        Settings.from_env()


def test_camera_credentials_are_loaded(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("CAMERA_USERNAME", "user")
    monkeypatch.setenv("CAMERA_PASSWORD", "pass")

    settings = Settings.from_env()
    assert (settings.camera_username, settings.camera_password) == ("user", "pass")


def test_self_test_mode_does_not_require_camera(monkeypatch):
    monkeypatch.delenv("CAMERA_URL", raising=False)
    monkeypatch.setenv("CLOUD_WS_URL", "ws://127.0.0.1:9/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "secret-key")

    settings = Settings.from_env(require_camera=False)
    assert settings.camera_url == ""


def test_low_target_fps_does_not_require_min_fps(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("TARGET_FPS", "0.5")

    settings = Settings.from_env()
    assert settings.target_fps == 0.5
    assert settings.min_fps == 0.5
