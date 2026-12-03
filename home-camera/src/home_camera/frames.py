"""Frame throttling, resizing and reconnect backoff."""

from __future__ import annotations

import io
import time
from threading import Event, Lock

from PIL import Image, UnidentifiedImageError


class FrameError(Exception):
    """A frame could not be decoded or encoded."""


class FrameThrottle:
    """Allows at most ``fps`` frames per second, dropping the rest.

    ``fps_provider`` (used by the relay) makes the adaptive rate the single
    source of truth: the throttle reads it on every frame, so a stale update
    from another thread cannot overwrite a newer rate.
    """

    def __init__(
        self,
        fps: float | None = None,
        clock=time.monotonic,
        *,
        fps_provider=None,
    ) -> None:
        if fps_provider is None and (fps is None or fps <= 0):
            raise ValueError("fps must be positive")
        if fps is not None and fps <= 0:
            raise ValueError("fps must be positive")
        self._fps = fps
        self._fps_provider = fps_provider
        self._clock = clock
        self._next_at: float | None = None

    @property
    def current_fps(self) -> float:
        if self._fps_provider is not None:
            return self._fps_provider()
        assert self._fps is not None
        return self._fps

    def set_fps(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError("fps must be positive")
        self._fps = fps

    def allow(self) -> bool:
        now = self._clock()
        if self._next_at is None or now >= self._next_at:
            # Schedule from now (not from the missed deadline) so a slow
            # consumer does not build up a burst of catch-up frames.
            self._next_at = now + 1.0 / self.current_fps
            return True
        return False


class AdaptiveFps:
    """Lowers fps when sends are slow or the send queue overflows.

    The rate is halved down to ``min_fps`` when a send takes longer than the
    current frame interval, and raised by 1 fps after ``recover_after``
    consistently fast sends, never above ``max_fps``. Lowering is immediate so
    a congested venue Wi-Fi does not build latency.
    """

    def __init__(
        self,
        max_fps: float,
        min_fps: float = 1.0,
        *,
        slow_factor: float = 1.2,
        fast_factor: float = 0.4,
        recover_after: int = 10,
    ) -> None:
        if max_fps <= 0 or min_fps <= 0 or min_fps > max_fps:
            raise ValueError("invalid fps bounds")
        if slow_factor <= 1 or not 0 < fast_factor < 1 or recover_after < 1:
            raise ValueError("invalid adaptive settings")
        self._max = max_fps
        self._min = min_fps
        self._current = max_fps
        self._slow_factor = slow_factor
        self._fast_factor = fast_factor
        self._recover_after = recover_after
        self._fast_streak = 0
        self._lock = Lock()

    @property
    def current_fps(self) -> float:
        with self._lock:
            return self._current

    def observe_send(self, elapsed: float) -> float | None:
        """Record one send. Returns the new fps when it changed."""
        with self._lock:
            interval = 1.0 / self._current
            if elapsed > interval * self._slow_factor:
                new = max(self._min, self._current / 2)
                self._fast_streak = 0
                return self._set_locked(new)
            if elapsed < interval * self._fast_factor:
                self._fast_streak += 1
                if self._fast_streak >= self._recover_after:
                    self._fast_streak = 0
                    return self._set_locked(min(self._max, self._current + 1.0))
                return None
            self._fast_streak = 0
            return None

    def observe_queue_drop(self) -> float | None:
        """Queue overflow means the link cannot keep up; lower fps."""
        with self._lock:
            self._fast_streak = 0
            return self._set_locked(max(self._min, self._current / 2))

    def _set_locked(self, value: float) -> float | None:
        if value == self._current:
            return None
        self._current = value
        return value


class ExponentialBackoff:
    """Initial, initial*factor, ... capped at ``maximum``."""

    def __init__(self, initial: float, maximum: float, factor: float = 2.0) -> None:
        if initial <= 0 or maximum < initial or factor < 1:
            raise ValueError("invalid backoff settings")
        self._initial = initial
        self._maximum = maximum
        self._factor = factor
        self._current: float | None = None

    def reset(self) -> None:
        self._current = None

    def next_delay(self) -> float:
        if self._current is None:
            self._current = self._initial
        else:
            self._current = min(self._current * self._factor, self._maximum)
        return self._current

    def wait(self, stop: Event) -> bool:
        """Sleep for the next delay. Returns False if asked to stop."""
        return not stop.wait(self.next_delay())


def encode_frame(
    frame: bytes,
    *,
    max_width: int,
    max_height: int,
    quality: int,
) -> bytes:
    """Downscale a JPEG frame to fit the limits and re-encode it.

    Images smaller than the limits are not upscaled.
    """
    try:
        with Image.open(io.BytesIO(frame)) as image:
            image.load()
            rgb = image.convert("RGB")
            if rgb.width > max_width or rgb.height > max_height:
                rgb.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            rgb.save(output, format="JPEG", quality=quality, optimize=False)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FrameError(str(exc)) from exc
