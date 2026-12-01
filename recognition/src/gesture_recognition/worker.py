"""Camera recognition worker orchestration."""

from __future__ import annotations

import logging
from collections import deque
from threading import Event

from .delivery.go_api_client import DeliveryError
from .domain.models import DetectionEvent
from .gestures.base import GestureEngineLike
from .inference.mediapipe_detector import MediaPipeDetector
from .stream.base import FrameSource

logger = logging.getLogger(__name__)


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

    def _queue_event(self, event: DetectionEvent) -> None:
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

    def _retry_pending(self, stop: Event) -> None:
        while self._pending and not stop.is_set():
            event = self._pending[0]
            try:
                self._client.send(event)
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
                return
            self._pending.popleft()

    def run(self, stop_event: Event | None = None) -> None:
        stop = stop_event or Event()
        sequence = 0
        self._source.start()
        try:
            while not stop.is_set():
                frame = self._source.read_latest(after_sequence=sequence)
                if frame is None:
                    self._retry_pending(stop)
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
                    self._queue_event(event)
                self._retry_pending(stop)
        finally:
            if self._pending:
                logger.warning(
                    "undelivered detections remain camera_id=%s count=%d",
                    self.camera_id,
                    len(self._pending),
                )
            self._source.stop()
            self._detector.close()
