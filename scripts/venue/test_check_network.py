"""check_network.py の単体テスト（模擬サーバー・外部依存なし）。"""

from __future__ import annotations

import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import check_network as network


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


class _WebSocketHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("X-API-Key") == "secret":
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.end_headers()
        else:
            self.send_response(401)
            self.end_headers()

    def log_message(self, *args: object) -> None:
        return


def _serve(handler) -> tuple[ThreadingHTTPServer, int, threading.Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_port, thread


def _unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class CameraCheckTest(unittest.TestCase):
    def test_camera_health_ok(self) -> None:
        server, port, _ = _serve(_Handler)
        try:
            result = network.check_camera(f"http://127.0.0.1:{port}")
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

    def test_camera_unreachable(self) -> None:
        result = network.check_camera(f"http://127.0.0.1:{_unused_port()}", timeout=0.3)
        self.assertEqual(result.status, network.NG)


class InternetCheckTest(unittest.TestCase):
    def test_internet_ok_on_loopback(self) -> None:
        server, port, _ = _serve(_Handler)
        try:
            result = network.check_internet(f"http://127.0.0.1:{port}/")
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

    def test_internet_rejects_plain_http_for_remote_host(self) -> None:
        result = network.check_internet("http://example.com/")
        self.assertEqual(result.status, network.NG)

    def test_internet_unreachable(self) -> None:
        result = network.check_internet(
            f"http://127.0.0.1:{_unused_port()}/", timeout=0.3
        )
        self.assertEqual(result.status, network.NG)


class GatewayTest(unittest.TestCase):
    def test_internet_ok_is_ok(self) -> None:
        result = network.evaluate_gateway(["192.168.10.1"], True)
        self.assertEqual(result.status, network.OK)

    def test_lan_side_gateway_is_ng(self) -> None:
        result = network.evaluate_gateway(["192.168.137.1"], False)
        self.assertEqual(result.status, network.NG)
        self.assertIn("LAN 側", result.detail)

    def test_other_gateway_without_internet_is_ng(self) -> None:
        result = network.evaluate_gateway(["10.0.0.1"], False)
        self.assertEqual(result.status, network.NG)

    def test_unknown_when_gateways_missing(self) -> None:
        result = network.evaluate_gateway([], False)
        self.assertEqual(result.status, network.UNKNOWN)

    def test_parse_linux_route(self) -> None:
        gateways = network.default_gateways(
            platform_name="linux",
            runner=lambda _: "default via 192.168.1.1 dev wlan0 proto dhcp\n",
        )
        self.assertEqual(gateways, ["192.168.1.1"])

    def test_parse_macos_route(self) -> None:
        gateways = network.default_gateways(
            platform_name="darwin",
            runner=lambda _: "route to: default\ngateway: 192.168.0.1\n",
        )
        self.assertEqual(gateways, ["192.168.0.1"])

    def test_parse_windows_ipconfig(self) -> None:
        output = (
            "Default Gateway . . . . . . . . . : 192.168.1.1\n"
            "デフォルト ゲートウェイ . . . . . : 192.168.1.1\n"
        )
        gateways = network.default_gateways(
            platform_name="win32", runner=lambda _: output
        )
        self.assertEqual(gateways, ["192.168.1.1"])


class WebSocketCheckTest(unittest.TestCase):
    def test_ws_handshake_ok(self) -> None:
        server, port, _ = _serve(_WebSocketHandler)
        try:
            result = network.check_ws(
                f"ws://127.0.0.1:{port}/ws/frames", api_key="secret"
            )
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

    def test_ws_rejects_wrong_key(self) -> None:
        server, port, _ = _serve(_WebSocketHandler)
        try:
            result = network.check_ws(
                f"ws://127.0.0.1:{port}/ws/frames", api_key="wrong"
            )
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.NG)
        self.assertIn("401", result.detail)

    def test_ws_unreachable(self) -> None:
        result = network.check_ws(
            f"ws://127.0.0.1:{_unused_port()}/ws/frames", timeout=0.3
        )
        self.assertEqual(result.status, network.NG)


class MainTest(unittest.TestCase):
    def test_exit_code_zero_when_no_ng(self) -> None:
        with mock.patch.object(network, "check_camera", return_value=network.CheckResult("camera", network.OK, "ok")), \
             mock.patch.object(network, "check_internet", return_value=network.CheckResult("internet", network.OK, "ok")), \
             mock.patch.object(network, "default_gateways", return_value=["10.0.0.1"]):
            code = network.main(["--camera-url", "http://camera"])
        self.assertEqual(code, 0)

    def test_exit_code_one_when_camera_ng(self) -> None:
        with mock.patch.object(network, "check_camera", return_value=network.CheckResult("camera", network.NG, "down")), \
             mock.patch.object(network, "check_internet", return_value=network.CheckResult("internet", network.OK, "ok")), \
             mock.patch.object(network, "default_gateways", return_value=["10.0.0.1"]):
            code = network.main(["--camera-url", "http://camera"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
