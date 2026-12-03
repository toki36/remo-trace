import io
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from home_camera.mjpeg import MjpegCamera, iter_jpeg_frames, parse_boundary

BOUNDARY = "frame-boundary-123"


def jpeg_bytes(color=(200, 30, 30), size=(64, 48)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="JPEG")
    return output.getvalue()


def multipart_body(frames: list[bytes], *, content_length: bool = True) -> bytes:
    parts: list[bytes] = [b"preamble before the first boundary\r\n"]
    for frame in frames:
        header = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
        if content_length:
            header += f"Content-Length: {len(frame)}\r\n"
        parts.append(header.encode() + b"\r\n" + frame + b"\r\n")
    parts.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(parts)


def test_parses_multipart_boundary():
    assert parse_boundary("multipart/x-mixed-replace; boundary=abc; charset=x") == "abc"
    assert parse_boundary('multipart/x-mixed-replace; boundary="quoted"') == "quoted"
    assert parse_boundary("text/plain") is None


def test_reads_content_length_frames():
    frames = [jpeg_bytes(), jpeg_bytes(color=(10, 20, 30))]

    parsed = list(iter_jpeg_frames(io.BytesIO(multipart_body(frames)), BOUNDARY))

    assert parsed == frames


def test_reads_frames_terminated_by_boundary():
    frames = [jpeg_bytes(), jpeg_bytes(color=(1, 2, 3))]

    parsed = list(
        iter_jpeg_frames(io.BytesIO(multipart_body(frames, content_length=False)), BOUNDARY)
    )

    assert parsed == frames


class ShortReadStream(io.BytesIO):
    """Returns at most 7 bytes per read to exercise marker splits."""

    def read(self, size=-1):  # noqa: D401 - test helper
        return super().read(7)


def test_handles_split_reads():
    frames = [jpeg_bytes(size=(80, 60))]

    parsed = list(iter_jpeg_frames(ShortReadStream(multipart_body(frames)), BOUNDARY))

    assert parsed == frames


def test_stops_at_closing_boundary():
    body = multipart_body([jpeg_bytes()])

    parsed = list(iter_jpeg_frames(io.BytesIO(body), BOUNDARY))

    assert len(parsed) == 1


class MjpegHandler(BaseHTTPRequestHandler):
    frames: list[bytes] = [jpeg_bytes()]
    authorization: str | None = None

    def do_GET(self):  # noqa: N802 - http.server API
        type(self).authorization = self.headers.get("Authorization")
        body = multipart_body(self.frames)
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *_args):
        pass


def test_reads_frames_over_http_with_basic_auth():
    handler = MjpegHandler
    handler.frames = [jpeg_bytes(), jpeg_bytes(color=(5, 5, 5))]
    handler.authorization = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stream"
    try:
        camera = MjpegCamera(url, username="user", password="pass", timeout_seconds=5)
        frames = list(camera.frames())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert frames == handler.frames
    assert handler.authorization is not None
    assert handler.authorization.startswith("Basic ")


def test_rejects_non_mjpeg_content_type():
    class PlainHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(jpeg_bytes())
            self.close_connection = True

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), PlainHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stream"
    try:
        with pytest.raises(Exception, match="Content-Type"):
            list(MjpegCamera(url, timeout_seconds=5).frames())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_times_out_when_the_camera_stops_sending():
    class SilentHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.end_headers()
            self.wfile.flush()
            time.sleep(1.5)
            self.close_connection = True

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SilentHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stream"
    try:
        started = time.monotonic()
        with pytest.raises(Exception, match="timed out|timeout|Timeout"):
            list(MjpegCamera(url, timeout_seconds=0.3).frames())
        assert time.monotonic() - started < 1.4
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
