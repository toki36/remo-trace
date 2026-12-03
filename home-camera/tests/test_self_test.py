import home_camera.self_test as self_test
from home_camera.self_test import Measurement, make_test_payload, measure, recommend


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 0.1
        return self.now


class FakeSender:
    def __init__(self, pong_after: int | None = None) -> None:
        self.sent = 0
        self.pings = 0
        self._pong_after = pong_after

    def connect(self) -> None:
        pass

    def send(self, payload: bytes) -> None:
        self.sent += 1

    def ping(self, timeout_seconds: float = 2.0) -> float | None:
        self.pings += 1
        if self._pong_after is not None and self.pings > self._pong_after:
            return None
        return 0.02

    def close(self) -> None:
        pass


def test_recommendation_thresholds():
    assert recommend(4.8).fps == 15
    assert recommend(4.79).fps == 10
    assert recommend(2.4).fps == 10
    assert recommend(1.2).fps == 8
    assert recommend(0.6).fps == 5
    assert recommend(0.1).fps == 2
    assert "ローカル認識" in recommend(0.1).note


def test_test_payload_has_jpeg_markers_and_size():
    payload = make_test_payload(2048)
    assert len(payload) == 2048
    assert payload.startswith(b"\xff\xd8")
    assert payload.endswith(b"\xff\xd9")


def test_measure_computes_upload_and_rtt():
    sender = FakeSender()
    result = measure(
        "ws://unused",
        "key",
        duration_seconds=0.2,
        payload_size=2048,
        ping_interval_seconds=0.01,
        sender=sender,
    )

    assert sender.sent > 0
    assert result.bytes_sent == sender.sent * 2048
    assert result.upload_mbps > 0
    assert result.rtt_median_ms == 20.0
    assert result.rtt_samples == sender.pings


def test_self_test_refuses_recommendation_without_ping(monkeypatch, capsys):
    monkeypatch.setenv("CLOUD_WS_URL", "ws://127.0.0.1:9/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "key")
    monkeypatch.setattr(
        self_test,
        "measure",
        lambda *args, **kwargs: Measurement(
            elapsed_seconds=1.0,
            bytes_sent=1_000_000,
            upload_mbps=100.0,
            rtt_median_ms=None,
            rtt_samples=0,
        ),
    )

    code = self_test.run_self_test(10, 30000)
    output = capsys.readouterr().out

    assert code == 1
    assert "推奨:" not in output
    assert "RTT" in output


def test_measure_stops_counting_after_pong_stops():
    sender = FakeSender(pong_after=2)
    result = measure(
        "ws://unused",
        "key",
        duration_seconds=0.2,
        payload_size=2048,
        ping_interval_seconds=0.01,
        sender=sender,
    )

    assert result.ping_timeouts > 0
    assert result.confirmed_bytes < result.bytes_sent
    assert result.upload_mbps > 0


def test_self_test_fails_when_ping_stops_mid_test(monkeypatch, capsys):
    monkeypatch.setenv("CLOUD_WS_URL", "ws://127.0.0.1:9/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "key")
    monkeypatch.setattr(
        self_test,
        "measure",
        lambda *args, **kwargs: Measurement(
            elapsed_seconds=5.0,
            bytes_sent=5_000_000,
            upload_mbps=8.0,
            rtt_median_ms=40.0,
            rtt_samples=4,
            confirmed_bytes=1_000_000,
            ping_timeouts=2,
        ),
    )

    code = self_test.run_self_test(10, 30000)
    output = capsys.readouterr().out

    assert code == 1
    assert "推奨:" not in output
    assert "途切れ" in output
