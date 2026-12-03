"""Main loop: camera frames in, throttled JPEG frames out."""

from __future__ import annotations

import logging
import queue
import time
from dataclasses import dataclass
from threading import Lock, Thread

from .config import Settings
from .frames import AdaptiveFps, ExponentialBackoff, FrameError, FrameThrottle, encode_frame
from .mjpeg import CameraError, MjpegCamera
from .uploader import CloudError, WebSocketSender


class LatestFrameQueue:
    """A tiny queue that keeps only the newest frames.

    When the queue is full, the oldest pending frame is discarded so a slow
    link never adds latency. The sender thread always sends the newest frame.
    """

    def __init__(self, maxsize: int = 1) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=maxsize)
        self._lock = Lock()
        self.dropped = 0

    def put(self, payload: bytes) -> bool:
        """Queue a frame. Returns True if an older frame was dropped."""
        dropped = False
        with self._lock:
            try:
                self._queue.put_nowait(payload)
                return False
            except queue.Full:
                pass
            try:
                self._queue.get_nowait()
                dropped = True
            except queue.Empty:
                # The sender took the frame between the full check and here.
                pass
            self._queue.put_nowait(payload)
            if dropped:
                self.dropped += 1
        return dropped

    def get(self, timeout: float) -> bytes | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def clear(self) -> int:
        cleared = 0
        with self._lock:
            while True:
                try:
                    self._queue.get_nowait()
                    cleared += 1
                except queue.Empty:
                    return cleared


@dataclass
class RelayStats:
    sent: int = 0
    dropped: int = 0
    queue_dropped: int = 0
    camera_errors: int = 0
    cloud_errors: int = 0
    frame_errors: int = 0


class CameraRelay:
    """Reads MJPEG, keeps only the target fps, and sends JPEGs to the cloud.

    The camera loop never blocks on the network: encoded frames go into a
    bounded queue (default size 1), where the oldest frame is dropped when the
    cloud cannot keep up. A separate sender thread reconnects with exponential
    backoff. Frames are never written to disk.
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
            token_kid=settings.cloud_token_kid,
            token_secret=settings.cloud_token_secret,
        )
        self._stop = stop
        self._clock = clock
        self._wait = wait or self._default_wait
        self._logger = logger or logging.getLogger("home_camera")
        self._adaptive = AdaptiveFps(
            max_fps=settings.target_fps,
            min_fps=settings.min_fps,
        )
        self._throttle = FrameThrottle(
            settings.target_fps,
            clock=clock,
            fps_provider=lambda: self._adaptive.current_fps,
        )
        self._queue = LatestFrameQueue(settings.send_queue_size)
        self._camera_backoff = ExponentialBackoff(
            settings.backoff_initial_seconds,
            settings.backoff_max_seconds,
        )
        self._cloud_backoff = ExponentialBackoff(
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
            "stats sent=%d dropped=%d queue_dropped=%d camera_errors=%d cloud_errors=%d frame_errors=%d fps=%.1f",
            self.stats.sent,
            self.stats.dropped,
            self.stats.queue_dropped,
            self.stats.camera_errors,
            self.stats.cloud_errors,
            self.stats.frame_errors,
            self._adaptive.current_fps,
        )

    def run(self) -> None:
        sender_thread = Thread(target=self._sender_loop, name="home-camera-sender", daemon=True)
        sender_thread.start()
        try:
            self._camera_loop()
        finally:
            sender_thread.join(timeout=5)
            self._log_stats(force=True)

    def _observe_send(self, elapsed: float) -> None:
        new_fps = self._adaptive.observe_send(elapsed)
        if new_fps is not None:
            self._logger.info(
                "adaptive fps changed to %.1f (send took %.3fs)",
                new_fps,
                elapsed,
            )

    def _on_queue_drop(self) -> None:
        self.stats.queue_dropped += 1
        if self.stats.queue_dropped == 1 or self.stats.queue_dropped % 100 == 0:
            self._logger.warning(
                "send queue full; dropped oldest frame (total=%d)",
                self.stats.queue_dropped,
            )
        new_fps = self._adaptive.observe_queue_drop()
        if new_fps is not None:
            self._logger.info("adaptive fps changed to %.1f (queue is full)", new_fps)

    def _sender_loop(self) -> None:
        while not self._stopped():
            sent_before = self.stats.sent
            try:
                self._sender.connect()
                self._logger.info("cloud connected: %s", self._settings.cloud_ws_url)
                while not self._stopped():
                    payload = self._queue.get(timeout=0.2)
                    if payload is None:
                        continue
                    started = time.perf_counter()
                    self._sender.send(payload)
                    elapsed = time.perf_counter() - started
                    self.stats.sent += 1
                    self._observe_send(elapsed)
                    if not self._logged_first_frame:
                        self._logged_first_frame = True
                        self._logger.info(
                            "first frame sent (%d bytes, %dx%d limit)",
                            len(payload),
                            self._settings.max_width,
                            self._settings.max_height,
                        )
                    self._log_stats()
            except CloudError as exc:
                self.stats.cloud_errors += 1
                self._logger.warning("cloud error: %s", exc)
            except Exception as exc:  # noqa: BLE001 - the relay keeps running on unexpected errors
                self.stats.cloud_errors += 1
                self._logger.exception("unexpected cloud sender error: %s", exc)
            finally:
                discarded = self._queue.clear()
                if discarded:
                    self.stats.queue_dropped += discarded
                    self._logger.info("discarded %d queued frame(s) on reconnect", discarded)
                self._sender.close()

            if self._stopped():
                break
            if self.stats.sent > sent_before:
                self._cloud_backoff.reset()
            delay = self._cloud_backoff.next_delay()
            self._logger.info("cloud reconnecting in %.1fs", delay)
            if self._wait(delay):
                break

    def _camera_loop(self) -> None:
        while not self._stopped():
            frames_seen = 0
            try:
                for frame in self._camera.frames():
                    if self._stopped():
                        return
                    frames_seen += 1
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
                    if self._queue.put(payload):
                        self._on_queue_drop()
                    self._log_stats()
                if not self._stopped():
                    raise CameraError("camera stream ended")
            except CameraError as exc:
                self.stats.camera_errors += 1
                self._logger.warning("camera error: %s", exc)
            except Exception as exc:  # noqa: BLE001 - the relay keeps running on unexpected errors
                self.stats.camera_errors += 1
                self._logger.exception("unexpected camera error: %s", exc)

            if self._stopped():
                return
            if frames_seen:
                self._camera_backoff.reset()
            delay = self._camera_backoff.next_delay()
            self._logger.info("camera reconnecting in %.1fs", delay)
            if self._wait(delay):
                return
