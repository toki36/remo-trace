#!/usr/bin/env python3
"""smoke_test.py のローカル proxy 向け Secure Cookie の再現テスト。

Cloud Run の front は HTTPS で `Set-Cookie: ...; Secure` を返す。gcloud の
proxy（http://127.0.0.1）経由でもブラウザと同じように Cookie を送れることを、
ログイン→操作ログ確認まで通して確かめる。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import smoke_test  # noqa: E402


class _MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: ANN002
        pass

    def _send(self, status: int, payload: dict, headers: dict | None = None) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")


class _State:
    def __init__(self) -> None:
        self.event_id = ""
        self.detection_key = ""
        self.login_count = 0


class _BackendHandler(_MockHandler):
    state: _State

    def do_GET(self):  # noqa: N802
        if self.path == "/api/healthz":
            self._send(200, {"status": "ok"})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path == "/internal/detections":
            body = self._body()
            self.state.event_id = body.get("event_id", "")
            self.state.detection_key = self.headers.get("X-API-Key", "")
            self._send(200, {"status": "rejected"})
            return
        self._send(404, {"error": "not found"})


class _FrontHandler(_MockHandler):
    state: _State

    def do_GET(self):  # noqa: N802
        if self.path == "/api/healthz":
            self._send(200, {"status": "ok"})
        elif self.path == "/api/auth/me":
            self._send(200, {"authEnabled": True, "authenticated": False})
        elif self.path == "/api/cameras":
            self._send(401, {"error": "unauthorized"})
        elif self.path.startswith("/api/logs"):
            if "remo_trace_session=test-session" in self.headers.get("Cookie", ""):
                self._send(
                    200,
                    {
                        "logs": [
                            {
                                "eventId": self.state.event_id,
                                "status": "FAILED",
                                "actionId": None,
                            }
                        ]
                    },
                )
            else:
                self._send(401, {"error": "unauthorized"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path == "/api/auth/login":
            self.state.login_count += 1
            body = self._body()
            if body.get("password") != "dummy-password":
                self._send(401, {"authenticated": False})
                return
            # Cloud Run の front と同じく Secure 属性を付ける。
            self._send(
                200,
                {"authenticated": True},
                {
                    "Set-Cookie": (
                        "remo_trace_session=test-session; Path=/; HttpOnly; "
                        "Secure; SameSite=Lax"
                    )
                },
            )
            return
        self._send(404, {"error": "not found"})


def _serve(handler_cls, state: _State) -> tuple[ThreadingHTTPServer, str]:
    handler = type(handler_cls.__name__, (handler_cls,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class SmokeSecureCookieTest(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["NO_PROXY"] = "127.0.0.1,localhost,::1"
        self.state = _State()
        self.front, front_url = _serve(_FrontHandler, self.state)
        self.backend, backend_url = _serve(_BackendHandler, self.state)
        self.front_url = front_url
        self.backend_url = backend_url

    def tearDown(self) -> None:
        for server in (self.front, self.backend):
            server.shutdown()
            server.server_close()

    def _args(self) -> argparse.Namespace:
        return argparse.Namespace(
            front_url=self.front_url,
            backend_url=self.backend_url,
            admin_password="dummy-password",
            internal_api_key="dummy-key",
            id_token="",
            allow_auth_disabled=False,
            wait=10,
            stop_start=False,
            project="",
            region="",
            sql_instance="",
            stop_start_timeout=10,
        )

    def test_secure_cookie_is_sent_through_local_proxy(self) -> None:
        import contextlib
        import io

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = smoke_test.run(self._args())
        report = output.getvalue()

        self.assertEqual(code, 0, report)
        self.assertEqual(self.state.login_count, 1, report)
        self.assertEqual(self.state.detection_key, "dummy-key")
        for name in ("ログイン", "操作ログへの記録（front 経由）"):
            line = next(
                (row for row in report.splitlines() if row.startswith(name)), ""
            )
            self.assertIn(smoke_test.OK, line, report)

    def test_http_to_non_local_host_is_still_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            smoke_test.ensure_safe_url("http://example.com", "front URL")

    def test_secure_cookie_is_not_sent_to_plain_http_non_local_host(self) -> None:
        import http.cookiejar
        import urllib.request

        policy = smoke_test.LocalhostSecureCookiePolicy()
        cookie = http.cookiejar.Cookie(
            0, "remo_trace_session", "abc", None, False, "example.com", False,
            False, "/", False, True, None, False, None, None, {},
        )
        request = urllib.request.Request("http://example.com/api/logs")
        self.assertFalse(policy.return_ok_secure(cookie, request))


    def test_cli_through_local_proxy(self) -> None:
        import subprocess

        script = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "smoke_test.py"
        )
        env = {
            **os.environ,
            "SMOKE_ADMIN_PASSWORD": "dummy-password",
            "SMOKE_INTERNAL_API_KEY": "dummy-key",
        }
        result = subprocess.run(
            [
                sys.executable,
                script,
                "--front-url",
                self.front_url,
                "--backend-url",
                self.backend_url,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            check=False,
        )
        report = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, report)
        for name in ("ログイン", "操作ログへの記録（front 経由）"):
            line = next(
                (row for row in report.splitlines() if row.startswith(name)), ""
            )
            self.assertIn(smoke_test.OK, line, report)



if __name__ == "__main__":
    unittest.main()
