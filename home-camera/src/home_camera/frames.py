"""Frame throttling, resizing and reconnect backoff."""

from __future__ import annotations

import io
import time
from threading import Event

from PIL import Image, UnidentifiedImageError


class FrameError(Exception):
    """A frame could not be decoded or encoded."""


class FrameThrottle:
    """Allows at most ``fps`` frames per second, dropping the rest."""

    def __init__(self, fps: float, clock=time.monotonic) -> None:
        if fps <= 0:
            raise ValueError("fps must be positive")
        self._interval = 1.0 / fps
        self._clock = clock
        self._next_at: float | None = None

    def allow(self) -> bool:
        now = self._clock()
        if self._next_at is None or now >= self._next_at:
            # Schedule from now (not from the missed deadline) so a slow
            # consumer does not build up a burst of catch-up frames.
            self._next_at = now + self._interval
            return True
        return False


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
