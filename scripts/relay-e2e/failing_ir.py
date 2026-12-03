"""常に 500 を返す偽の赤外線コントローラー（中継役の失敗経路の確認用）。"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server の API
        self._json(200, {"ok": True, "state": "failing"})

    def do_POST(self) -> None:  # noqa: N802 - http.server の API
        self._json(500, {"error": "simulated infrared failure"})

    def log_message(self, *_args) -> None:
        return


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
