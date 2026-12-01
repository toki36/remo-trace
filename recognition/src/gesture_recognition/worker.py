"""Camera recognition worker orchestration."""

from __future__ import annotations

import logging
from collections import deque
from threading import Event, Lock, Thread

from .delivery.go_api_client import DeliveryError, NonRetryableDeliveryError
from .domain.models import DetectionEvent
from .gestures.base import GestureEngineLike
from .inference.mediapipe_detector import MediaPipeDetector
from .stream.base import FrameSource

logger = logging.getLogger(__name__)

# 再送はフレーム処理を止めないよう別スレッドで行い、失敗が続く間は間隔を広げる。
_RETRY_INITIAL_SECONDS = 0.2
_RETRY_MAX_SECONDS = 5.0
_IDLE_WAIT_SECONDS = 0.1


class RecognitionWorker:
    """Connect one camera source to inference, rules, and Go delivery."""

    def __init__(
        self,
        *,
        camera_id: str,
        source: FrameSource,
        detector: MediaPipeDetector,
        engine: GestureEngineLike,
        client: object,
        frame_poll_interval_seconds: float = 0.001,
        detection_min_confidence: float = 0.50,
        delivery_queue_size: int = 32,
    ) -> None:
        if not camera_id:
            raise ValueError("camera_id must not be empty")
        if frame_poll_interval_seconds <= 0:
            raise ValueError("frame_poll_interval_seconds must be positive")
        if not 0.0 <= detection_min_confidence <= 1.0:
            raise ValueError("detection_min_confidence must be between 0 and 1")
        if delivery_queue_size <= 0:
            raise ValueError("delivery_queue_size must be positive")
        self.camera_id = camera_id
        self._source = source
        self._detector = detector
        self._engine = engine
        self._client = client
        self._poll_interval = frame_poll_interval_seconds
        self._detection_min_confidence = detection_min_confidence
        self._delivery_queue_size = delivery_queue_size
        # 送信に失敗した検出イベント。古い順に再送し、満杯なら最も古いものを捨てる。
        self._pending: deque[DetectionEvent] = deque()
        self._pending_lock = Lock()
        self._wakeup = Event()
        self._sender: Thread | None = None

    def _queue_event(self, event: DetectionEvent) -> None:
        with self._pending_lock:
            if any(pending.event_id == event.event_id for pending in self._pending):
                return
            if len(self._pending) >= self._delivery_queue_size:
                dropped = self._pending.popleft()
                logger.warning(
                    "detection delivery queue is full, dropping oldest "
                    "camera_id=%s event_id=%s motion_code=%s queue_size=%d",
                    self.camera_id,
                    dropped.event_id,
                    dropped.motion_code,
                    self._delivery_queue_size,
                )
            self._pending.append(event)
        self._wakeup.set()

    def _drop_from_queue(self, event: DetectionEvent) -> None:
        with self._pending_lock:
            if self._pending and self._pending[0].event_id == event.event_id:
                self._pending.popleft()

    def _send_event(self, event: DetectionEvent) -> None:
        try:
            self._client.send(event)
        except NonRetryableDeliveryError as exc:
            # 4xx は再送しても通らない。先頭に残して後続を塞がず、捨てる。
            logger.error(
                "detection delivery rejected permanently, dropping event "
                "camera_id=%s motion_code=%s event_id=%s error=%s",
                self.camera_id,
                event.motion_code,
                event.event_id,
                exc,
            )
        except DeliveryError as exc:
            logger.error(
                "detection delivery failed camera_id=%s motion_code=%s "
                "event_id=%s queued=%d error=%s",
                self.camera_id,
                event.motion_code,
                event.event_id,
                len(self._pending),
                exc,
            )
            self._queue_event(event)

    def _delivery_loop(self, stop: Event) -> None:
        delay = _RETRY_INITIAL_SECONDS
        while not stop.is_set():
            with self._pending_lock:
                event = self._pending[0] if self._pending else None
            if event is None:
                self._wakeup.wait(_IDLE_WAIT_SECONDS)
                self._wakeup.clear()
                continue
            try:
                self._client.send(event)
            except NonRetryableDeliveryError as exc:
                self._drop_from_queue(event)
                logger.error(
                    "detection delivery rejected permanently, dropping event "
                    "camera_id=%s motion_code=%s event_id=%s error=%s",
                    self.camera_id,
                    event.motion_code,
                    event.event_id,
                    exc,
                )
                delay = _RETRY_INITIAL_SECONDS
                continue
            except DeliveryError as exc:
                logger.error(
                    "detection delivery failed camera_id=%s motion_code=%s "
                    "event_id=%s queued=%d error=%s",
                    self.camera_id,
                    event.motion_code,
                    event.event_id,
                    len(self._pending),
                    exc,
                )
                # フレーム処理は別スレッドのまま進め、次回まで間隔を空ける。
                stop.wait(delay)
                delay = min(delay * 2, _RETRY_MAX_SECONDS)
                continue
            self._drop_from_queue(event)
            delay = _RETRY_INITIAL_SECONDS

    def run(self, stop_event: Event | None = None) -> None:
        stop = stop_event or Event()
        sequence = 0
        self._source.start()
        self._sender = Thread(
            target=self._delivery_loop,
            args=(stop,),
            name=f"delivery-{self.camera_id}",
            daemon=True,
        )
        self._sender.start()
        try:
            while not stop.is_set():
                frame = self._source.read_latest(after_sequence=sequence)
                if frame is None:
                    stop.wait(self._poll_interval)
                    continue
                sequence = frame.sequence

                try:
                    landmarks = self._detector.detect(frame)
                except ValueError as exc:
                    logger.warning("invalid camera frame camera_id=%s error=%s", self.camera_id, exc)
                    continue

                for detection in self._engine.update(landmarks):
                    if detection.confidence < self._detection_min_confidence:
                        logger.debug(
                            "detection rejected below confidence threshold "
                            "camera_id=%s motion_code=%s confidence=%.3f "
                            "threshold=%.3f",
                            self.camera_id,
                            detection.motion_code,
                            detection.confidence,
                            self._detection_min_confidence,
                        )
                        continue
                    event = DetectionEvent.create(
                        camera_id=self.camera_id,
                        motion_code=detection.motion_code,
                        confidence=detection.confidence,
                        detected_at=landmarks.captured_at,
                    )
                    self._send_event(event)
                if stop.is_set():
                    break
        finally:
            with self._pending_lock:
                remaining = len(self._pending)
            if remaining:
                logger.warning(
                    "undelivered detections remain camera_id=%s count=%d",
                    self.camera_id,
                    remaining,
                )
            self._wakeup.set()
            # 送信スレッドはデーモンなので、送信中でも停止を待たずに戻る。
            self._source.stop()
            self._detector.close()
