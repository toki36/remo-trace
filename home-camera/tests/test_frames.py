import io
from threading import Event

import pytest
from PIL import Image

from home_camera.frames import (
    AdaptiveFps,
    ExponentialBackoff,
    FrameError,
    FrameThrottle,
    encode_frame,
)


def jpeg_bytes(size) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, (120, 60, 30)).save(output, format="JPEG")
    return output.getvalue()


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_throttle_allows_target_fps_and_drops_the_rest():
    clock = FakeClock()
    throttle = FrameThrottle(2.0, clock=clock)

    assert throttle.allow() is True  # t=0.0, next 0.5
    clock.now = 0.1
    assert throttle.allow() is False
    clock.now = 0.5
    assert throttle.allow() is True  # next 1.0
    clock.now = 0.9
    assert throttle.allow() is False
    clock.now = 1.0
    assert throttle.allow() is True


def test_throttle_does_not_burst_after_a_slow_consumer():
    clock = FakeClock()
    throttle = FrameThrottle(1.0, clock=clock)
    assert throttle.allow() is True
    clock.now = 10.0
    assert throttle.allow() is True
    clock.now = 10.1
    assert throttle.allow() is False


def test_downscales_large_frames_within_limits():
    encoded = encode_frame(jpeg_bytes((1280, 720)), max_width=640, max_height=480, quality=70)

    with Image.open(io.BytesIO(encoded)) as image:
        assert image.width <= 640
        assert image.height <= 480
        assert abs(image.width / image.height - 1280 / 720) < 0.02


def test_does_not_upscale_small_frames():
    encoded = encode_frame(jpeg_bytes((32, 24)), max_width=640, max_height=480, quality=70)

    with Image.open(io.BytesIO(encoded)) as image:
        assert (image.width, image.height) == (32, 24)


def test_invalid_frame_raises_frame_error():
    with pytest.raises(FrameError):
        encode_frame(b"not a jpeg", max_width=640, max_height=480, quality=70)


def test_backoff_grows_and_caps():
    backoff = ExponentialBackoff(initial=1.0, maximum=8.0, factor=2.0)

    delays = [backoff.next_delay() for _ in range(5)]

    assert delays == [1.0, 2.0, 4.0, 8.0, 8.0]
    backoff.reset()
    assert backoff.next_delay() == 1.0


def test_backoff_wait_stops_early():
    backoff = ExponentialBackoff(initial=60.0, maximum=60.0)
    stop = Event()
    stop.set()

    assert backoff.wait(stop) is False


def test_adaptive_fps_halves_on_slow_send_and_clamps_at_min():
    adaptive = AdaptiveFps(max_fps=15, min_fps=1)

    assert adaptive.observe_send(0.2) == 7.5
    assert adaptive.observe_send(0.2) == 3.75
    assert adaptive.observe_send(0.5) == 1.875
    assert adaptive.observe_send(1.0) == 1.0
    assert adaptive.observe_send(1.0) is None  # already at the floor


def test_adaptive_fps_recovers_slowly_after_fast_sends():
    adaptive = AdaptiveFps(max_fps=15, min_fps=1)
    adaptive.observe_send(0.2)
    assert adaptive.current_fps == 7.5

    changed = None
    for _ in range(10):
        changed = adaptive.observe_send(0.001)
    assert changed == 8.5


def test_adaptive_fps_drops_on_queue_overflow():
    adaptive = AdaptiveFps(max_fps=8, min_fps=1)

    assert adaptive.observe_queue_drop() == 4.0
    assert adaptive.observe_queue_drop() == 2.0


def test_throttle_fps_can_be_changed():
    clock = FakeClock()
    throttle = FrameThrottle(2.0, clock=clock)
    assert throttle.allow() is True  # next 0.5
    clock.now = 0.3
    assert throttle.allow() is False
    throttle.set_fps(1.0)  # the already-scheduled 0.5 still fires once
    clock.now = 0.6
    assert throttle.allow() is True  # next 1.6
    clock.now = 1.5
    assert throttle.allow() is False
    clock.now = 1.6
    assert throttle.allow() is True


def test_throttle_reads_the_provider_each_time():
    clock = FakeClock()
    rates = [4.0, 2.0]
    throttle = FrameThrottle(
        clock=clock,
        fps_provider=lambda: rates[0],
    )
    assert throttle.current_fps == 4.0
    assert throttle.allow() is True  # next 0.25
    rates[0] = 2.0
    assert throttle.current_fps == 2.0
    clock.now = 0.5
    assert throttle.allow() is True  # next 1.0 at the new rate
