import logging
import time
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

from gesture_recognition.delivery.go_api_client import (
    DeliveryError,
    NonRetryableDeliveryError,
)
from gesture_recognition.delivery.null import NullDeliveryClient
from gesture_recognition.domain.models import (
    CapturedFrame,
    DetectionEvent,
    HandObservation,
    Landmark,
    LandmarkFrame,
)
from gesture_recognition.gestures.base import GestureDetection
from gesture_recognition.gestures.engine import GestureEngine
from gesture_recognition.gestures.rules import RightHandRaisedRule
from gesture_recognition.worker import RecognitionWorker


def _landmark_frame(at: datetime) -> LandmarkFrame:
    pose = {
        "RIGHT_WRIST": Landmark(0.45, 0.2, visibility=0.9),
        "RIGHT_ELBOW": Landmark(0.45, 0.45, visibility=0.9),
        "RIGHT_SHOULDER": Landmark(0.45, 0.55, visibility=0.9),
    }
    hand = HandObservation("Right", tuple(Landmark(0.4, 0.3) for _ in range(21)))
    return LandmarkFrame(at, pose, (hand,))


class FakeSource:
    def __init__(self) -> None:
        self.frames = [
            CapturedFrame(b"one", datetime(2026, 8, 5, tzinfo=timezone.utc), 1),
            CapturedFrame(b"two", datetime(2026, 8, 5, tzinfo=timezone.utc), 2),
        ]
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def read_latest(self, after_sequence: int = 0):
        for frame in self.frames:
            if frame.sequence > after_sequence:
                return frame
        return None


class FakeDetector:
    def __init__(self) -> None:
        self.closed = False
        self.calls = 0

    def detect(self, frame: CapturedFrame) -> LandmarkFrame:
        self.calls += 1
        return _landmark_frame(
            frame.captured_at + timedelta(seconds=frame.sequence * 0.6)
        )

    def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self, stop: Event) -> None:
        self.events = []
        self.stop = stop

    def send(self, event) -> None:
        self.events.append(event)
        self.stop.set()


class ThresholdEngine:
    def __init__(self) -> None:
        self.calls = 0

    def update(self, _frame: LandmarkFrame):
        self.calls += 1
        if self.calls == 1:
            return (
                GestureDetection("LOW_CONFIDENCE", 0.49),
                GestureDetection("ACCEPTED", 0.50),
            )
        return ()

    def reset(self) -> None:
        pass


def test_worker_connects_pipeline_and_delivers_detection() -> None:
    stop = Event()
    source = FakeSource()
    detector = FakeDetector()
    client = FakeClient(stop)
    worker = RecognitionWorker(
        camera_id="camera-1",
        source=source,
        detector=detector,
        engine=GestureEngine((RightHandRaisedRule(hold_seconds=0.5),)),
        client=client,
    )

    worker.run(stop)

    assert source.started is True
    assert source.stopped is True
    assert detector.closed is True
    assert detector.calls == 2
    assert len(client.events) == 1
    assert client.events[0].camera_id == "camera-1"

def test_worker_does_not_deliver_detection_below_confidence_threshold() -> None:
    stop = Event()
    client = FakeClient(stop)
    worker = RecognitionWorker(
        camera_id="camera-1",
        source=FakeSource(),
        detector=FakeDetector(),
        engine=ThresholdEngine(),
        client=client,
        detection_min_confidence=0.50,
    )

    worker.run(stop)

    assert [event.motion_code for event in client.events] == ["ACCEPTED"]
    assert client.events[0].confidence == 0.50


class ScriptedSource:
    """指定した回数だけフレームを返し、必要なら最後に停止する。"""

    def __init__(
        self, stop: Event, *, frames: int, stop_after_reads: int | None = None
    ) -> None:
        self._stop = stop
        self._frames = frames
        self._stop_after_reads = stop_after_reads or frames + 1
        self.reads = 0
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def read_latest(self, after_sequence: int = 0):
        self.reads += 1
        if self.reads >= self._stop_after_reads:
            self._stop.set()
        if self.reads <= self._frames:
            return CapturedFrame(
                b"frame", datetime(2026, 8, 5, tzinfo=timezone.utc), self.reads
            )
        return None


class ScriptedClient:
    """最初の failures 回は一時失敗し、その後の送信を記録する。"""

    def __init__(self, *, failures: int) -> None:
        self.failures = failures
        self.attempts: list[str] = []
        self.delivered: list[str] = []

    def send(self, event) -> None:
        self.attempts.append(event.event_id)
        if len(self.attempts) <= self.failures:
            raise DeliveryError("temporary failure")
        self.delivered.append(event.event_id)


class NonRetryableOnceClient:
    """最初の1回だけ 4xx（再送不可）を返し、以後は成功する。"""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self.delivered: list[str] = []

    def send(self, event) -> None:
        self.attempts.append(event.event_id)
        if len(self.attempts) == 1:
            raise NonRetryableDeliveryError("Go API rejected event status=400")
        self.delivered.append(event.event_id)


class RejectingClient:
    """指定した event_id は 4xx、それ以外は成功する。"""

    def __init__(self, rejected: set[str]) -> None:
        self.rejected = rejected
        self.attempts: list[str] = []
        self.delivered: list[str] = []

    def send(self, event) -> None:
        self.attempts.append(event.event_id)
        if event.event_id in self.rejected:
            raise NonRetryableDeliveryError("Go API rejected event status=400")
        self.delivered.append(event.event_id)


class EveryFrameEngine:
    def update(self, _frame: LandmarkFrame):
        return (GestureDetection("MOTION_X", 0.9),)


def _event() -> DetectionEvent:
    return DetectionEvent.create(
        camera_id="camera-1",
        motion_code="MOTION_X",
        confidence=0.9,
        detected_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
    )


def _worker(stop: Event, source, client, **kwargs) -> RecognitionWorker:
    return RecognitionWorker(
        camera_id="camera-1",
        source=source,
        detector=FakeDetector(),
        engine=EveryFrameEngine(),
        client=client,
        **kwargs,
    )


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_worker_retries_failed_detection_in_background_and_delivers_once() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=1, stop_after_reads=100_000)
    client = ScriptedClient(failures=2)
    worker = _worker(stop, source, client)

    runner = Thread(target=worker.run, args=(stop,), daemon=True)
    runner.start()
    try:
        assert _wait_for(lambda: len(client.delivered) == 1)
    finally:
        stop.set()
        runner.join(timeout=5)
        if worker._sender is not None:
            worker._sender.join(timeout=5)

    assert not runner.is_alive()
    assert len(client.attempts) == 3
    assert client.delivered == [client.attempts[0]]
    assert len(worker._pending) == 0


def test_worker_drops_oldest_event_when_queue_is_full(caplog) -> None:
    stop = Event()
    worker = _worker(
        stop,
        ScriptedSource(stop, frames=1),
        NullDeliveryClient(),
        delivery_queue_size=2,
    )
    events = [_event() for _ in range(3)]

    with caplog.at_level(logging.WARNING):
        for event in events:
            worker._queue_event(event)

    assert [event.event_id for event in worker._pending] == [
        events[1].event_id,
        events[2].event_id,
    ]
    overflow = [
        record for record in caplog.records if "dropping oldest" in record.message
    ]
    assert len(overflow) == 1


def test_worker_drops_non_retryable_delivery_and_continues() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=2, stop_after_reads=100_000)
    client = NonRetryableOnceClient()
    worker = _worker(stop, source, client)

    runner = Thread(target=worker.run, args=(stop,), daemon=True)
    runner.start()
    try:
        assert _wait_for(lambda: len(client.delivered) == 1)
    finally:
        stop.set()
        runner.join(timeout=5)
        if worker._sender is not None:
            worker._sender.join(timeout=5)

    assert len(client.attempts) == 2
    assert client.delivered == [client.attempts[1]]
    assert len(worker._pending) == 0


def test_worker_does_not_block_queue_on_non_retryable_head() -> None:
    stop = Event()
    rejected = _event()
    accepted = _event()
    client = RejectingClient({rejected.event_id})
    worker = _worker(stop, ScriptedSource(stop, frames=1), client)
    worker._queue_event(rejected)
    worker._queue_event(accepted)

    sender = Thread(target=worker._delivery_loop, args=(stop,), daemon=True)
    sender.start()
    try:
        assert _wait_for(lambda: client.delivered == [accepted.event_id])
    finally:
        stop.set()
        sender.join(timeout=5)

    assert not sender.is_alive()
    assert len(worker._pending) == 0


def test_worker_delivers_pending_events_in_order_after_recovery() -> None:
    stop = Event()
    events = [_event() for _ in range(3)]
    client = ScriptedClient(failures=2)
    worker = _worker(stop, ScriptedSource(stop, frames=1), client)
    for event in events:
        worker._queue_event(event)

    sender = Thread(target=worker._delivery_loop, args=(stop,), daemon=True)
    sender.start()
    try:
        assert _wait_for(lambda: len(client.delivered) == 3)
    finally:
        stop.set()
        sender.join(timeout=5)

    assert client.delivered == [event.event_id for event in events]
    assert len(worker._pending) == 0


def test_worker_stops_promptly_and_keeps_pending_events() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=1, stop_after_reads=100_000)
    client = ScriptedClient(failures=1_000)
    worker = _worker(stop, source, client)

    runner = Thread(target=worker.run, args=(stop,), daemon=True)
    runner.start()
    assert _wait_for(lambda: len(client.attempts) >= 2)
    started = time.monotonic()
    stop.set()
    runner.join(timeout=5)

    assert not runner.is_alive()
    assert time.monotonic() - started < 1.0
    assert len(worker._pending) == 1


def test_worker_does_not_start_delivery_when_stopped() -> None:
    stop = Event()
    stop.set()
    source = ScriptedSource(stop, frames=1)
    client = ScriptedClient(failures=0)
    worker = _worker(stop, source, client)

    worker.run(stop)
    if worker._sender is not None:
        worker._sender.join(timeout=5)

    assert client.attempts == []
    assert source.started is True
    assert source.stopped is True


def test_worker_does_not_queue_the_same_event_twice() -> None:
    stop = Event()
    worker = _worker(stop, ScriptedSource(stop, frames=1), NullDeliveryClient())
    event = _event()

    worker._queue_event(event)
    worker._queue_event(event)

    assert len(worker._pending) == 1


def test_worker_rejects_non_positive_queue_size() -> None:
    stop = Event()
    with pytest.raises(ValueError):
        _worker(
            stop,
            ScriptedSource(stop, frames=1),
            NullDeliveryClient(),
            delivery_queue_size=0,
        )


class FakePreviewState:
    def __init__(self) -> None:
        self.landmarks = []
        self.detections = []

    def update_landmarks(
        self, frame: LandmarkFrame, *, sequence=None, video_frame=None
    ) -> None:
        self.landmarks.append((frame, sequence, video_frame))

    def update_detection(
        self, motion_code, confidence, detected_at, *, sequence=None
    ) -> None:
        self.detections.append((motion_code, confidence, detected_at, sequence))


class FakePreview:
    def __init__(self) -> None:
        self.state = FakePreviewState()


def test_worker_updates_preview_with_landmarks_and_accepted_detection() -> None:
    stop = Event()
    preview = FakePreview()
    worker = RecognitionWorker(
        camera_id="camera-1",
        source=FakeSource(),
        detector=FakeDetector(),
        engine=ThresholdEngine(),
        client=FakeClient(stop),
        preview=preview,
    )

    worker.run(stop)

    assert preview.state.landmarks, "landmarks were not published to the preview"
    published = preview.state.landmarks[0]
    assert published[2] is not None, "the recognized JPEG was not paired with landmarks"
    assert published[2].sequence == published[1], "the pair must be from the same frame"
    assert [item[0] for item in preview.state.detections] == ["ACCEPTED"]
