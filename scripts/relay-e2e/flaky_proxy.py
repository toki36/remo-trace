"""backend へのプロキシ。最初の result 報告だけ 500 を返す（結果再送の確認用）。"""

from __future__ import annotations

import http.client
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

UPSTREAM = urlsplit(os.environ.get("UPSTREAM", "http://backend:8080"))
FAIL_RESULT_ONCE = os.environ.get("FAIL_RESULT_ONCE", "1") == "1"

_lock = threading.Lock()
state = {"failed_results": 0, "forwarded": 0}


def _should_fail(path: str) -> bool:
    if not FAIL_RESULT_ONCE or not path.endswith("/result"):
        return False
    with _lock:
        if state["failed_results"] > 0:
            return False
        state["failed_results"] += 1
        return True


class Handler(BaseHTTPRequestHandler):
    def _proxy(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None

        if self.path == "/__state":
            self._json(200, state)
            return

        if method == "POST" and _should_fail(self.path.split("?")[0]):
            self._json(500, {"error": "simulated result failure"})
            return

        connection = http.client.HTTPConnection(UPSTREAM.hostname, UPSTREAM.port, timeout=10)
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in {"host", "connection", "content-length"}
        }
        try:
            connection.request(method, self.path, body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            with _lock:
                state["forwarded"] += 1
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() in {"connection", "transfer-encoding", "content-length"}:
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        finally:
            connection.close()

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server の API
        self._proxy("GET")

    def do_POST(self) -> None:  # noqa: N802 - http.server の API
        self._proxy("POST")

    def log_message(self, *_args) -> None:
        return


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8090"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
