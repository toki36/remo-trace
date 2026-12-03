"""Environment configuration for the camera relay."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse


class ConfigurationError(ValueError):
    """Raised when a required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    camera_url: str
    cloud_ws_url: str
    cloud_api_key: str
    cloud_token_kid: str | None = None
    cloud_token_secret: str | None = None
    target_fps: float = 15.0
    min_fps: float = 1.0
    send_queue_size: int = 1
    max_width: int = 640
    max_height: int = 480
    jpeg_quality: int = 70
    camera_timeout_seconds: float = 5.0
    backoff_initial_seconds: float = 1.0
    backoff_max_seconds: float = 30.0
    log_interval_seconds: float = 30.0
    camera_username: str | None = None
    camera_password: str | None = None
    camera_api_key: str | None = None

    @classmethod
    def from_env(cls, *, require_camera: bool = True) -> "Settings":
        camera_url = _required("CAMERA_URL") if require_camera else (os.getenv("CAMERA_URL") or "").strip()
        cloud_ws_url = _required("CLOUD_WS_URL")
        cloud_api_key = (os.getenv("CLOUD_API_KEY") or "").strip()
        cloud_token_kid = (os.getenv("CLOUD_TOKEN_KID") or "").strip() or None
        cloud_token_secret = (os.getenv("CLOUD_TOKEN_SECRET") or "").strip() or None

        if camera_url:
            _check_scheme("CAMERA_URL", camera_url, {"http", "https"})
        _check_cloud_ws_url(
            cloud_ws_url, allow_insecure=_flag("CLOUD_ALLOW_INSECURE_WS")
        )

        target_fps = _number("TARGET_FPS", 15.0)
        settings = cls(
            camera_url=camera_url,
            cloud_ws_url=cloud_ws_url,
            cloud_api_key=cloud_api_key,
            cloud_token_kid=cloud_token_kid,
            cloud_token_secret=cloud_token_secret,
            target_fps=target_fps,
            # A low TARGET_FPS must still be valid when MIN_FPS is omitted.
            min_fps=_number("MIN_FPS", min(1.0, target_fps)),
            send_queue_size=_integer("SEND_QUEUE_SIZE", 1),
            max_width=_integer("MAX_WIDTH", 640),
            max_height=_integer("MAX_HEIGHT", 480),
            jpeg_quality=_integer("JPEG_QUALITY", 70),
            camera_timeout_seconds=_number("CAMERA_TIMEOUT_SECONDS", 5.0),
            backoff_initial_seconds=_number("BACKOFF_INITIAL_SECONDS", 1.0),
            backoff_max_seconds=_number("BACKOFF_MAX_SECONDS", 30.0),
            log_interval_seconds=_number("LOG_INTERVAL_SECONDS", 30.0),
            camera_username=os.getenv("CAMERA_USERNAME") or None,
            camera_password=os.getenv("CAMERA_PASSWORD") or None,
            # カメラが X-API-Key を使う場合の鍵。Secret Manager 由来の末尾改行を落とす。
            camera_api_key=os.getenv("CAMERA_API_KEY", "").strip() or None,
        )
        settings._validate()
        return settings

    def _validate(self) -> None:
        if not 0.1 <= self.target_fps <= 30:
            raise ConfigurationError("TARGET_FPS must be between 0.1 and 30")
        if not 0.1 <= self.min_fps <= self.target_fps:
            raise ConfigurationError("MIN_FPS must be between 0.1 and TARGET_FPS")
        if not 1 <= self.send_queue_size <= 10:
            raise ConfigurationError("SEND_QUEUE_SIZE must be between 1 and 10")
        if self.max_width < 16 or self.max_height < 16:
            raise ConfigurationError("MAX_WIDTH and MAX_HEIGHT must be at least 16")
        if not 1 <= self.jpeg_quality <= 95:
            raise ConfigurationError("JPEG_QUALITY must be between 1 and 95")
        if self.camera_timeout_seconds <= 0:
            raise ConfigurationError("CAMERA_TIMEOUT_SECONDS must be positive")
        if self.backoff_initial_seconds <= 0:
            raise ConfigurationError("BACKOFF_INITIAL_SECONDS must be positive")
        if self.backoff_max_seconds < self.backoff_initial_seconds:
            raise ConfigurationError("BACKOFF_MAX_SECONDS must be >= BACKOFF_INITIAL_SECONDS")
        if self.log_interval_seconds <= 0:
            raise ConfigurationError("LOG_INTERVAL_SECONDS must be positive")
        if (self.cloud_token_kid is None) != (self.cloud_token_secret is None):
            raise ConfigurationError(
                "set both CLOUD_TOKEN_KID and CLOUD_TOKEN_SECRET, or neither"
            )
        if self.cloud_token_kid and not re.fullmatch(
            r"[a-z0-9]{1,16}", self.cloud_token_kid
        ):
            raise ConfigurationError("CLOUD_TOKEN_KID must match [a-z0-9]{1,16}")
        if not self.cloud_api_key and self.cloud_token_kid is None:
            raise ConfigurationError(
                "CLOUD_API_KEY or CLOUD_TOKEN_KID/CLOUD_TOKEN_SECRET is required"
            )
        if (self.camera_username is None) != (self.camera_password is None):
            raise ConfigurationError("set both CAMERA_USERNAME and CAMERA_PASSWORD, or neither")
        if self.camera_api_key and self.camera_username is not None:
            # 設計 §2.2: カメラの認証は X-API-Key か Basic のどちらか一方だけ。
            raise ConfigurationError(
                "set either CAMERA_API_KEY or CAMERA_USERNAME/CAMERA_PASSWORD, not both"
            )


def _required(name: str) -> str:
    value = (os.getenv(name) or "").strip()
    if not value:
        raise ConfigurationError(f"{name} is required")
    return value


def _check_scheme(name: str, value: str, allowed: set[str]) -> None:
    scheme = urlparse(value).scheme.lower()
    if scheme not in allowed:
        raise ConfigurationError(f"{name} must use one of: {', '.join(sorted(allowed))}")


# ローカルの模擬サーバーだけ ws:// を許可する。それ以外は鍵が平文になるため wss:// 必須。
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _check_cloud_ws_url(value: str, *, allow_insecure: bool = False) -> None:
    parsed = urlparse(value)
    scheme = parsed.scheme.lower()
    if scheme not in {"ws", "wss"}:
        raise ConfigurationError("CLOUD_WS_URL must use one of: ws, wss")
    if (
        scheme == "ws"
        and (parsed.hostname or "").lower() not in LOCAL_HOSTS
        and not allow_insecure
    ):
        raise ConfigurationError(
            "CLOUD_WS_URL must use wss:// except for localhost/127.0.0.1/::1 "
            "(CLOUD_ALLOW_INSECURE_WS=true is only for local compose tests)"
        )


def _flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _number(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc


def _integer(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
