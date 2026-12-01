import logging
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

from gesture_recognition.delivery.go_api_client import DeliveryError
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
    """指定した回数だけフレームを返し、最後に停止する。"""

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
    """最初の failures 回は失敗し、その後の送信は記録する。"""

    def __init__(
        self,
        *,
        failures: int,
        stop_after_attempts: int | None = None,
        stop: Event | None = None,
    ) -> None:
        self.failures = failures
        self.stop_after_attempts = stop_after_attempts
        self.stop = stop
        self.attempts: list[str] = []
        self.delivered: list[str] = []

    def send(self, event) -> None:
        self.attempts.append(event.event_id)
        if (
            self.stop is not None
            and self.stop_after_attempts is not None
            and len(self.attempts) >= self.stop_after_attempts
        ):
            self.stop.set()
        if len(self.attempts) <= self.failures:
            raise DeliveryError("temporary failure")
        self.delivered.append(event.event_id)


class EveryFrameEngine:
    def update(self, _frame: LandmarkFrame):
        return (GestureDetection("MOTION_X", 0.9),)


def _worker(stop: Event, source, client, **kwargs) -> RecognitionWorker:
    return RecognitionWorker(
        camera_id="camera-1",
        source=source,
        detector=FakeDetector(),
        engine=EveryFrameEngine(),
        client=client,
        **kwargs,
    )


def test_worker_retries_failed_detection_and_delivers_once() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=1, stop_after_reads=6)
    client = ScriptedClient(failures=2)
    worker = _worker(stop, source, client)

    worker.run(stop)

    assert len(client.attempts) == 3
    assert client.delivered == [client.attempts[0]]
    assert len(worker._pending) == 0


def test_worker_drops_oldest_event_when_queue_is_full(caplog) -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=1000)
    client = ScriptedClient(failures=1000, stop_after_attempts=40, stop=stop)
    worker = _worker(stop, source, client, delivery_queue_size=32)

    with caplog.at_level(logging.WARNING):
        worker.run(stop)

    assert len(client.attempts) == 40
    assert client.delivered == []
    assert len(worker._pending) == 32
    overflow = [record for record in caplog.records if "dropping oldest" in record.message]
    assert len(overflow) == 8


def test_worker_stops_promptly_and_keeps_pending_events() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=1, stop_after_reads=100)
    client = ScriptedClient(failures=1000, stop_after_attempts=3, stop=stop)
    worker = _worker(stop, source, client)

    thread = Thread(target=worker.run, args=(stop,), daemon=True)
    thread.start()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert len(client.attempts) == 3
    assert len(worker._pending) == 1


def test_worker_does_not_start_delivery_when_stopped() -> None:
    stop = Event()
    stop.set()
    source = ScriptedSource(stop, frames=1)
    client = ScriptedClient(failures=0)
    worker = _worker(stop, source, client)

    worker.run(stop)

    assert client.attempts == []
    assert source.started is True
    assert source.stopped is True


def test_worker_does_not_queue_the_same_event_twice() -> None:
    stop = Event()
    worker = _worker(stop, ScriptedSource(stop, frames=1), NullDeliveryClient())
    event = DetectionEvent.create(
        camera_id="camera-1",
        motion_code="MOTION_X",
        confidence=0.9,
        detected_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
    )

    worker._queue_event(event)
    worker._queue_event(event)

    assert len(worker._pending) == 1


def test_worker_rejects_non_positive_queue_size() -> None:
    stop = Event()
    with pytest.raises(ValueError):
        _worker(stop, ScriptedSource(stop, frames=1), NullDeliveryClient(), delivery_queue_size=0)


def test_worker_delivers_pending_events_in_order_after_recovery() -> None:
    stop = Event()
    source = ScriptedSource(stop, frames=3, stop_after_reads=20)
    client = ScriptedClient(failures=3)
    worker = _worker(stop, source, client)

    worker.run(stop)

    assert len(client.attempts) == 6
    assert len(client.delivered) == 3
    assert len(set(client.delivered)) == 3
    assert client.attempts[3:] == client.delivered
    assert len(worker._pending) == 0
