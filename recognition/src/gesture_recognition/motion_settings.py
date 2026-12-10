"""Keep the enabled motion set in sync with the Go backend."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from http.client import HTTPException
from threading import Event, Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .domain.models import LandmarkFrame
from .gestures.base import GestureDetection, GestureEngineLike
from .gestures.catalog import SUPPORTED_MOTION_CODES

logger = logging.getLogger(__name__)

UrlOpener = Callable[..., object]
EngineFactory = Callable[[frozenset[str]], GestureEngineLike]


class MotionSettingsError(RuntimeError):
    """Raised when the enabled-motion settings cannot be read."""


class MotionSettingsClient:
    """Fetch the enabled motion codes from GET /internal/motions."""

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 3.0,
        api_key: str = "",
        opener: UrlOpener = urlopen,
    ) -> None:
        if not url:
            raise ValueError("motions API URL must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.url = url
        self._timeout = timeout_seconds
        self._api_key = api_key
        self._opener = opener

    def fetch_disabled(self) -> frozenset[str]:
        request = Request(
            self.url,
            method="GET",
            headers={
                "Accept": "application/json",
                **({"X-API-Key": self._api_key} if self._api_key else {}),
            },
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:  # type: ignore[union-attr]
                status = getattr(response, "status", 200)
                if not 200 <= status < 300:
                    raise MotionSettingsError(
                        f"motions API returned status={status}"
                    )
                payload = json.load(response)
        except HTTPError as exc:
            raise MotionSettingsError(
                f"motions API returned status={exc.code}"
            ) from exc
        except (URLError, TimeoutError, OSError, ValueError, HTTPException) as exc:
            # IncompleteRead は宣言より短い応答で起きる。設定取得の失敗として
            # 扱わないと、起動時のフォールバックと定期更新が止まる。
            raise MotionSettingsError("failed to fetch motion settings") from exc
        return disabled_from_payload(payload)


def fetch_disabled_or_fallback(
    client: MotionSettingsClient,
    fallback: frozenset[str],
) -> frozenset[str]:
    """Use the fallback allowlist when the first fetch fails."""

    try:
        return client.fetch_disabled()
    except MotionSettingsError as exc:
        logger.warning(
            "motion settings unavailable, using the fixed allowlist error=%s",
            exc,
        )
        return fallback


def disabled_from_payload(payload: object) -> frozenset[str]:
    """Return catalogue codes that the backend did not mark as enabled."""

    if not isinstance(payload, dict):
        raise MotionSettingsError("motion settings response must be an object")
    motions = payload.get("motions")
    if not isinstance(motions, list):
        raise MotionSettingsError("motion settings response is missing motions")

    enabled: set[str] = set()
    for item in motions:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        if isinstance(code, str) and item.get("isEnabled") is True:
            enabled.add(code)
    return frozenset(
        code for code in SUPPORTED_MOTION_CODES if code not in enabled
    )


class RefreshableMotionEngine:
    """Swap the gesture engine when the enabled set changes.

    The worker calls update() from its frame thread while the refresher
    rebuilds the engine on another thread, so the engine reference is
    swapped under a lock.
    """

    def __init__(
        self,
        *,
        factory: EngineFactory,
        disabled: frozenset[str],
        client: MotionSettingsClient,
        refresh_seconds: float,
    ) -> None:
        if refresh_seconds <= 0:
            raise ValueError("refresh_seconds must be positive")
        self._factory = factory
        self._disabled = disabled
        self._client = client
        self._refresh_seconds = refresh_seconds
        self._engine = factory(disabled)
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None

    @property
    def disabled(self) -> frozenset[str]:
        return self._disabled

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = Thread(
            target=self._loop,
            name="motion-settings",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def update(self, frame: LandmarkFrame) -> tuple[GestureDetection, ...]:
        with self._lock:
            engine = self._engine
        return engine.update(frame)

    def reset(self) -> None:
        with self._lock:
            self._engine.reset()

    def refresh_once(self) -> bool:
        """Fetch once and rebuild the engine only when the set changed."""

        try:
            disabled = self._client.fetch_disabled()
        except MotionSettingsError as exc:
            logger.warning(
                "motion settings unavailable, keeping the current motions error=%s",
                exc,
            )
            return False
        if disabled == self._disabled:
            return False
        engine = self._factory(disabled)
        with self._lock:
            self._engine = engine
            self._disabled = disabled
        logger.info(
            "motion settings changed disabled=%s",
            ",".join(sorted(disabled)) or "(none)",
        )
        return True

    def _loop(self) -> None:
        while not self._stop.wait(self._refresh_seconds):
            self.refresh_once()
