import io
from threading import Event

from PIL import Image

from home_camera.config import Settings
from home_camera.mjpeg import CameraError
from home_camera.relay import CameraRelay
from home_camera.uploader import CloudError


def jpeg_bytes(size=(320, 240)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(output, format="JPEG")
    return output.getvalue()


def settings(**overrides) -> Settings:
    values = dict(
        camera_url="http://camera.local/stream",
        cloud_ws_url="ws://cloud.local/ws/frames",
        cloud_api_key="secret-key",
        target_fps=2.0,
        max_width=160,
        max_height=120,
        jpeg_quality=70,
        camera_timeout_seconds=5.0,
        backoff_initial_seconds=0.001,
        backoff_max_seconds=0.004,
        log_interval_seconds=60.0,
    )
    values.update(overrides)
    return Settings(**values)


class SteppingClock:
    """Advances 1 second per call so every throttled frame is due."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        value = self.now
        self.now += 1.0
        return value


class FakeCamera:
    def __init__(self, frames, fail_first: int = 0) -> None:
        self._frames = frames
        self._fail_first = fail_first
        self.calls = 0

    def frames(self):
        self.calls += 1
        if self.calls <= self._fail_first:
            raise CameraError("camera down")
        while True:
            yield from self._frames


class FakeSender:
    def __init__(
        self,
        stop: Event,
        *,
        fail_connects: int = 0,
        fail_send_numbers: set[int] | None = None,
        stop_after: int = 2,
    ) -> None:
        self._stop = stop
        self._fail_connects = fail_connects
        self._fail_send_numbers = fail_send_numbers or set()
        self._stop_after = stop_after
        self.connects = 0
        self.attempts = 0
        self.sent: list[bytes] = []
        self.closed = 0

    def connect(self) -> None:
        self.connects += 1
        if self.connects <= self._fail_connects:
            raise CloudError("cloud down")

    def send(self, payload: bytes) -> None:
        self.attempts += 1
        if self.attempts in self._fail_send_numbers:
            raise CloudError("connection dropped")
        self.sent.append(payload)
        if len(self.sent) >= self._stop_after:
            self._stop.set()

    def close(self) -> None:
        self.closed += 1


def test_retries_after_initial_cloud_connect_failure():
    stop = Event()
    sender = FakeSender(stop, fail_connects=1, stop_after=2)
    camera = FakeCamera([jpeg_bytes()])
    relay = CameraRelay(
        settings(),
        camera=camera,
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
    )

    relay.run()

    assert sender.connects == 2
    assert len(sender.sent) == 2
    assert relay.stats.cloud_errors == 1
    assert relay.stats.sent == 2


def test_reconnects_camera_after_stream_error():
    stop = Event()
    sender = FakeSender(stop, stop_after=1)
    camera = FakeCamera([jpeg_bytes()], fail_first=1)
    relay = CameraRelay(
        settings(),
        camera=camera,
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
    )

    relay.run()

    assert camera.calls == 2
    assert relay.stats.camera_errors == 1
    assert len(sender.sent) == 1


def test_reconnects_cloud_after_send_error():
    stop = Event()
    sender = FakeSender(stop, fail_send_numbers={1}, stop_after=2)
    camera = FakeCamera([jpeg_bytes()])
    relay = CameraRelay(
        settings(),
        camera=camera,
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
    )

    relay.run()

    assert sender.connects == 2
    assert relay.stats.cloud_errors == 1
    assert relay.stats.sent == 2


def test_stops_and_closes_sender():
    stop = Event()
    sender = FakeSender(stop, stop_after=1)
    relay = CameraRelay(
        settings(),
        camera=FakeCamera([jpeg_bytes()]),
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
    )

    relay.run()

    assert stop.is_set()
    assert sender.closed >= 1


def test_resizes_before_sending():
    stop = Event()
    sender = FakeSender(stop, stop_after=1)
    relay = CameraRelay(
        settings(max_width=80, max_height=60),
        camera=FakeCamera([jpeg_bytes((320, 240))]),
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
    )

    relay.run()

    with Image.open(io.BytesIO(sender.sent[0])) as image:
        assert image.width <= 80
        assert image.height <= 60


class SessionFlakySender:
    """Sends one frame per session, then drops the connection."""

    def __init__(self, stop: Event, fail_after: int) -> None:
        self._stop = stop
        self._fail_after = fail_after
        self.connects = 0
        self.session_sent = 0
        self.sent: list[bytes] = []
        self.failures = 0

    def connect(self) -> None:
        self.connects += 1
        self.session_sent = 0

    def send(self, payload: bytes) -> None:
        self.session_sent += 1
        if self.session_sent == 1:
            self.sent.append(payload)
            return
        self.failures += 1
        if self.failures >= self._fail_after:
            self._stop.set()
        raise CloudError("dropped after a healthy frame")

    def close(self) -> None:
        pass


def test_backoff_resets_after_a_session_that_sent_frames():
    stop = Event()
    sender = SessionFlakySender(stop, fail_after=3)
    delays: list[float] = []
    relay = CameraRelay(
        settings(backoff_initial_seconds=1.0, backoff_max_seconds=30.0),
        camera=FakeCamera([jpeg_bytes()]),
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
        wait=lambda delay: delays.append(delay) or False,
    )

    relay.run()

    # Each session delivered a frame before dropping, so the delay must stay
    # at the initial value instead of growing 1 -> 2 -> 4 ...
    assert delays == [1.0, 1.0], delays
    assert sender.connects == 3
    assert relay.stats.sent == 3


class AlwaysFailConnectSender:
    def __init__(self, stop: Event, stop_at: int) -> None:
        self._stop = stop
        self._stop_at = stop_at
        self.connects = 0

    def connect(self) -> None:
        self.connects += 1
        if self.connects >= self._stop_at:
            self._stop.set()
        raise CloudError("cloud down")

    def send(self, payload: bytes) -> None:
        raise AssertionError("send must not be called")

    def close(self) -> None:
        pass


def test_backoff_still_grows_without_a_successful_frame():
    stop = Event()
    sender = AlwaysFailConnectSender(stop, stop_at=4)
    delays: list[float] = []
    relay = CameraRelay(
        settings(backoff_initial_seconds=1.0, backoff_max_seconds=30.0),
        camera=FakeCamera([jpeg_bytes()]),
        sender=sender,
        stop=stop,
        clock=SteppingClock(),
        wait=lambda delay: delays.append(delay) or False,
    )

    relay.run()

    assert delays == [1.0, 2.0, 4.0], delays
