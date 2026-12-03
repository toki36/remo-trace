#!/usr/bin/env python3
"""模擬 MJPEG カメラ（試験用）。

固定の JPEG を multipart/x-mixed-replace で 15 fps で流すだけ。生成映像で
MediaPipe の人体検出はできないため、認識側は検出境界をテスト用に差し替える
（scripts/recognition-e2e/recognition_entry.py）。映像はディスクに保存しない。
"""

from __future__ import annotations

import io
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import sleep

from PIL import Image


def _make_frame() -> bytes:
    """640x480 のノイズ画像を JPEG にする（映像は保存しない）。

    フレームを毎回 30〜50 KB にすることで、TCP のバッファに溜まらず
    home-camera が 1 枚ずつ読める（小さい画像だとまとめて届き、間引きで
    ほとんど捨てられる）。
    """
    image = Image.new("RGB", (640, 480))
    pixels = image.load()
    seed = 1
    for y in range(0, 480, 4):
        for x in range(0, 640, 4):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            color = (seed & 0xFF, (seed >> 8) & 0xFF, (seed >> 16) & 0xFF)
            for dy in range(4):
                for dx in range(4):
                    pixels[x + dx, y + dy] = color
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=70)
    return output.getvalue()


JPEG = _make_frame()
BOUNDARY = "frame"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - HTTP メソッド名
        if self.path != "/stream":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header(
            "Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}"
        )
        self.end_headers()
        try:
            while True:
                self.wfile.write(f"--{BOUNDARY}\r\n".encode())
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(JPEG)}\r\n\r\n".encode())
                self.wfile.write(JPEG)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                sleep(1 / 15)
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, *args: object) -> None:
        return


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
