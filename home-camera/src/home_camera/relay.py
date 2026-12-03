"""Main loop: camera frames in, throttled JPEG frames out."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .config import Settings
from .frames import ExponentialBackoff, FrameError, FrameThrottle, encode_frame
from .mjpeg import CameraError, MjpegCamera
from .uploader import CloudError, WebSocketSender


@dataclass
class RelayStats:
    sent: int = 0
    dropped: int = 0
    camera_errors: int = 0
    cloud_errors: int = 0
    frame_errors: int = 0


class CameraRelay:
    """Reads MJPEG, keeps only the target fps, and sends JPEGs to the cloud.

    Any camera or cloud failure closes both connections and retries with
    exponential backoff. Frames received while disconnected are dropped; they
    are never queued to disk or to an unbounded buffer.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        camera=None,
        sender=None,
        stop=None,
        clock=time.monotonic,
        wait=None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._settings = settings
        self._camera = camera or MjpegCamera(
            settings.camera_url,
            timeout_seconds=settings.camera_timeout_seconds,
            username=settings.camera_username,
            password=settings.camera_password,
            api_key=settings.camera_api_key,
        )
        self._sender = sender or WebSocketSender(
            settings.cloud_ws_url,
            settings.cloud_api_key,
        )
        self._stop = stop
        self._clock = clock
        self._wait = wait or self._default_wait
        self._logger = logger or logging.getLogger("home_camera")
        self._throttle = FrameThrottle(settings.target_fps, clock=clock)
        self._backoff = ExponentialBackoff(
            settings.backoff_initial_seconds,
            settings.backoff_max_seconds,
        )
        self.stats = RelayStats()
        self._last_log = clock()
        self._logged_first_frame = False

    def _stopped(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    def _default_wait(self, delay: float) -> bool:
        """Wait before reconnecting. Returns True if asked to stop."""
        if self._stop is not None:
            return self._stop.wait(delay)
        time.sleep(delay)
        return False

    def _log_stats(self, force: bool = False) -> None:
        now = self._clock()
        if not force and now - self._last_log < self._settings.log_interval_seconds:
            return
        self._last_log = now
        self._logger.info(
            "stats sent=%d dropped=%d camera_errors=%d cloud_errors=%d frame_errors=%d",
            self.stats.sent,
            self.stats.dropped,
            self.stats.camera_errors,
            self.stats.cloud_errors,
            self.stats.frame_errors,
        )

    def run(self) -> None:
        while not self._stopped():
            sent_before = self.stats.sent
            try:
                self._sender.connect()
                self._logger.info("cloud connected: %s", self._settings.cloud_ws_url)
                self._consume()
                if not self._stopped():
                    raise CameraError("camera stream ended")
            except CameraError as exc:
                self.stats.camera_errors += 1
                self._logger.warning("camera error: %s", exc)
            except CloudError as exc:
                self.stats.cloud_errors += 1
                self._logger.warning("cloud error: %s", exc)
            finally:
                sent_in_session = self.stats.sent > sent_before
                self._sender.close()
                self._log_stats(force=True)

            if self._stopped():
                break
            if sent_in_session:
                # A session that delivered at least one frame is healthy, even
                # if it later dropped; the next reconnect starts from the
                # initial delay instead of growing without bound.
                self._backoff.reset()
            delay = self._backoff.next_delay()
            self._logger.info("reconnecting in %.1fs", delay)
            if self._wait(delay):
                break

    def _consume(self) -> None:
        for frame in self._camera.frames():
            if self._stopped():
                return
            if not self._throttle.allow():
                self.stats.dropped += 1
                continue
            try:
                payload = encode_frame(
                    frame,
                    max_width=self._settings.max_width,
                    max_height=self._settings.max_height,
                    quality=self._settings.jpeg_quality,
                )
            except FrameError as exc:
                self.stats.frame_errors += 1
                self._logger.warning("skipping invalid frame: %s", exc)
                continue
            try:
                self._sender.send(payload)
            except CloudError:
                raise
            self.stats.sent += 1
            if not self._logged_first_frame:
                self._logged_first_frame = True
                self._logger.info(
                    "first frame sent (%d bytes, %dx%d limit)",
                    len(payload),
                    self._settings.max_width,
                    self._settings.max_height,
                )
            self._log_stats()
