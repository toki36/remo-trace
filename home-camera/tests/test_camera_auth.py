"""CAMERA_API_KEY (X-API-Key) for the ESP32 MJPEG stream."""

from __future__ import annotations

import base64
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

from home_camera.config import Settings
from home_camera.mjpeg import MjpegCamera

BOUNDARY = "auth-boundary"


def jpeg_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (32, 24), (20, 40, 60)).save(output, format="JPEG")
    return output.getvalue()


def multipart_body() -> bytes:
    frame = jpeg_bytes()
    return (
        f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n".encode()
        + frame
        + f"\r\n--{BOUNDARY}--\r\n".encode()
    )


class AuthHandler(BaseHTTPRequestHandler):
    seen: list[dict[str, str]] = []

    def do_GET(self):  # noqa: N802 - http.server API
        type(self).seen.append({name.lower(): value for name, value in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.end_headers()
        self.wfile.write(multipart_body())
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *_args):
        pass


def capture_headers(**camera_kwargs) -> dict[str, str]:
    AuthHandler.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), AuthHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stream"
    try:
        list(MjpegCamera(url, timeout_seconds=5, **camera_kwargs).frames())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert len(AuthHandler.seen) == 1
    return AuthHandler.seen[0]


def test_sends_api_key_when_configured():
    headers = capture_headers(api_key="camera-secret")

    assert headers["x-api-key"] == "camera-secret"
    assert "authorization" not in headers


def test_does_not_send_api_key_when_unset():
    headers = capture_headers()

    assert "x-api-key" not in headers
    assert "authorization" not in headers


def test_basic_auth_and_api_key_can_be_combined():
    headers = capture_headers(username="user", password="pass", api_key="camera-secret")

    assert headers["x-api-key"] == "camera-secret"
    scheme, _, token = headers["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(token).decode() == "user:pass"


def test_config_reads_and_trims_camera_api_key(monkeypatch):
    monkeypatch.setenv("CAMERA_URL", "http://camera.local/stream")
    monkeypatch.setenv("CLOUD_WS_URL", "wss://example.invalid/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "cloud-key")
    monkeypatch.setenv("CAMERA_API_KEY", " camera-secret\n")

    settings = Settings.from_env()
    assert settings.camera_api_key == "camera-secret"


def test_config_leaves_camera_api_key_unset(monkeypatch):
    monkeypatch.setenv("CAMERA_URL", "http://camera.local/stream")
    monkeypatch.setenv("CLOUD_WS_URL", "wss://example.invalid/ws/frames")
    monkeypatch.setenv("CLOUD_API_KEY", "cloud-key")
    monkeypatch.delenv("CAMERA_API_KEY", raising=False)

    settings = Settings.from_env()
    assert settings.camera_api_key is None
