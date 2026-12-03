import socket
import sys
import threading
import time
from pathlib import Path
from queue import Queue

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

import home_camera.self_test as self_test
from home_camera.self_test import Measurement, make_test_payload, measure, recommend
from home_camera.uploader import WebSocketSender

# 認識サービスの実際のフレーム検査（#211）と通しで確かめる。
_RECOGNITION_SRC = Path(__file__).resolve().parents[2] / "recognition" / "src"
if str(_RECOGNITION_SRC) not in sys.path:
    sys.path.insert(0, str(_RECOGNITION_SRC))

from gesture_recognition.stream.websocket import (  # noqa: E402
    WebSocketFrameSource,
    _jpeg_dimensions,
)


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


def test_test_payload_has_readable_dimensions():
    payload = make_test_payload(2048)
    assert _jpeg_dimensions(payload) == (1, 1)


class _PacedSender:
    """Real WebSocketSender, paced at the recognition rate limit (20 fps)."""

    def __init__(self, url: str, api_key: str, interval: float = 0.05) -> None:
        self._inner = WebSocketSender(url, api_key)
        self._interval = interval

    def connect(self) -> None:
        self._inner.connect()

    def send(self, payload: bytes) -> None:
        self._inner.send(payload)
        time.sleep(self._interval)

    def ping(self, timeout_seconds: float = 2.0) -> float | None:
        return self._inner.ping(timeout_seconds)

    def close(self) -> None:
        self._inner.close()


def _start_header_server(queue: Queue):
    def handler(connection) -> None:
        queue.put(
            {
                "authorization": connection.request.headers.get("Authorization"),
                "x_api_key": connection.request.headers.get("X-API-Key"),
            }
        )
        try:
            for _ in connection:
                pass
        except ConnectionClosed:
            pass

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def _stop_header_server(server, thread) -> None:
    server.shutdown()
    thread.join(timeout=5)


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_measure_survives_frame_source_idle_timeout():
    source = WebSocketFrameSource(
        host="127.0.0.1",
        port=0,
        api_key="self-test-key",
        allow_legacy_key=True,
        idle_timeout_seconds=0.5,
    )
    source.start()
    url = f"ws://127.0.0.1:{source.port}/ws/frames"
    try:
        result = measure(
            url,
            "self-test-key",
            duration_seconds=1.2,
            payload_size=2048,
            ping_interval_seconds=0.1,
            sender=_PacedSender(url, "self-test-key"),
        )
    finally:
        source.stop()

    assert result.ping_timeouts == 0
    assert result.confirmed_bytes > 0
    assert source.get_status().frames_received > 0


def test_measure_uses_hmac_token_when_configured() -> None:
    received: Queue = Queue()
    server, port, thread = _start_header_server(received)
    try:
        measure(
            f"ws://127.0.0.1:{port}/ws/frames",
            token_kid="k1",
            token_secret="self-test-secret",
            duration_seconds=0.2,
            payload_size=2048,
            ping_interval_seconds=0.05,
        )
        headers = received.get(timeout=5)
    finally:
        _stop_header_server(server, thread)

    assert headers["authorization"].startswith("Bearer v1.k1.")
    assert headers["x_api_key"] is None


def test_measure_uses_legacy_key_without_token_settings() -> None:
    received: Queue = Queue()
    server, port, thread = _start_header_server(received)
    try:
        measure(
            f"ws://127.0.0.1:{port}/ws/frames",
            "legacy-key",
            duration_seconds=0.2,
            payload_size=2048,
            ping_interval_seconds=0.05,
        )
        headers = received.get(timeout=5)
    finally:
        _stop_header_server(server, thread)

    assert headers["x_api_key"] == "legacy-key"
    assert headers["authorization"] is None


def test_run_self_test_does_not_print_token(monkeypatch, capsys) -> None:
    monkeypatch.setenv(
        "CLOUD_WS_URL", f"ws://127.0.0.1:{_unused_port()}/ws/frames"
    )
    monkeypatch.setenv("CLOUD_TOKEN_KID", "k1")
    monkeypatch.setenv("CLOUD_TOKEN_SECRET", "self-test-secret")
    monkeypatch.delenv("CLOUD_API_KEY", raising=False)

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()

    assert code == 1
    assert "self-test-secret" not in captured.out + captured.err
    assert "Bearer" not in captured.out + captured.err


def test_run_self_test_does_not_print_error_body(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLOUD_WS_URL", "ws://127.0.0.1:9/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "legacy-key")

    def fail(*args, **kwargs) -> Measurement:
        raise self_test.CloudError("server said: self-test-secret?token=leak")

    monkeypatch.setattr(self_test, "measure", fail)

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()

    assert code == 1
    assert "self-test-secret" not in captured.out + captured.err
    assert "token=leak" not in captured.out + captured.err


def test_run_self_test_rejects_url_credentials_and_query(monkeypatch, capsys) -> None:
    monkeypatch.setenv(
        "CLOUD_WS_URL",
        "ws://user:self-test-secret@127.0.0.1:9/ws/frames?token=leak",
    )
    monkeypatch.setenv("CLOUD_API_KEY", "legacy-key")

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()
    text = captured.out + captured.err

    assert code == 2
    assert "資格情報" in text
    assert "self-test-secret" not in text
    assert "token=leak" not in text


def test_run_self_test_rejects_invalid_port_without_echo(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLOUD_WS_URL", "ws://127.0.0.1:not-a-port/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "legacy-key")

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()
    text = captured.out + captured.err

    assert code == 2
    assert "形式" in text
    assert "not-a-port" not in text


def test_run_self_test_rejects_unparseable_url_without_echo(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLOUD_WS_URL", "ws://[bad-self-test-secret/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "legacy-key")

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()
    text = captured.out + captured.err

    assert code == 2
    assert "bad-self-test-secret" not in text


def test_run_self_test_hides_settings_value_error(monkeypatch, capsys) -> None:
    class BrokenSettings:
        @classmethod
        def from_env(cls, **kwargs):
            raise ValueError("bad setting: self-test-secret")

    monkeypatch.setattr(self_test, "Settings", BrokenSettings)

    code = self_test.run_self_test(1, 2048)
    captured = capsys.readouterr()
    text = captured.out + captured.err

    assert code == 2
    assert "形式" in text
    assert "self-test-secret" not in text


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
