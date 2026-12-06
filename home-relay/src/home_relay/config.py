"""Environment-based relay configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from collections.abc import Mapping


class ConfigurationError(ValueError):
    """Raised when required relay configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class Settings:
    cloud_api_url: str
    relay_token: str
    ir_controller_url: str
    controller_id: str = "main-ir"
    ir_api_key: str = ""
    poll_interval_seconds: float = 0.2
    learning_poll_interval_seconds: float = 1.0
    # 命令が無いときに cloud の claim を保留する秒数（backend 側の上限は25秒）。
    claim_wait_seconds: int = 20
    request_timeout_seconds: float = 10.0
    max_backoff_seconds: float = 60.0
    claim_limit: int = 5
    max_pending_results: int = 100
    seen_history: int = 1000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        values = os.environ if env is None else env
        cloud_api_url = _required(values, "CLOUD_API_URL").rstrip("/")
        relay_token = _required(values, "RELAY_TOKEN")
        ir_controller_url = _required(values, "IR_CONTROLLER_URL").rstrip("/")
        controller_id = values.get("CONTROLLER_ID", "main-ir").strip() or "main-ir"
        return cls(
            cloud_api_url=cloud_api_url,
            relay_token=relay_token,
            ir_controller_url=ir_controller_url,
            controller_id=controller_id,
            ir_api_key=values.get("IR_CONTROLLER_API_KEY", "").strip(),
            poll_interval_seconds=_positive(
                values, "POLL_INTERVAL_SECONDS", 0.2
            ),
            learning_poll_interval_seconds=_positive(
                values, "LEARNING_POLL_INTERVAL_SECONDS", 1.0
            ),
            claim_wait_seconds=_bounded_int(
                values, "CLAIM_WAIT_SECONDS", 20, 0, 25
            ),
            request_timeout_seconds=_positive(
                values, "REQUEST_TIMEOUT_SECONDS", 10.0
            ),
            max_backoff_seconds=_positive(values, "MAX_BACKOFF_SECONDS", 60.0),
            claim_limit=_positive_int(values, "CLAIM_LIMIT", 5),
            max_pending_results=_positive_int(
                values, "MAX_PENDING_RESULTS", 100
            ),
            seen_history=_positive_int(values, "SEEN_HISTORY", 1000),
        )


def _required(values: Mapping[str, str], key: str) -> str:
    value = values.get(key, "").strip()
    if not value:
        raise ConfigurationError(f"{key} is required")
    return value


def _positive(values: Mapping[str, str], key: str, default: float) -> float:
    raw = values.get(key)
    try:
        value = default if raw in (None, "") else float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{key} must be a number") from exc
    if value <= 0:
        raise ConfigurationError(f"{key} must be greater than zero")
    return value


def _bounded_int(
    values: Mapping[str, str], key: str, default: int, minimum: int, maximum: int
) -> int:
    raw = values.get(key)
    try:
        value = default if raw in (None, "") else int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{key} must be an integer") from exc
    if value < minimum or value > maximum:
        raise ConfigurationError(
            f"{key} must be between {minimum} and {maximum}"
        )
    return value


def _positive_int(values: Mapping[str, str], key: str, default: int) -> int:
    raw = values.get(key)
    try:
        value = default if raw in (None, "") else int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{key} must be an integer") from exc
    if value <= 0:
        raise ConfigurationError(f"{key} must be greater than zero")
    return value
