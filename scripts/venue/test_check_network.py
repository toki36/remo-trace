"""check_network.py の単体テスト（模擬サーバー・外部依存なし）。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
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


class _KeyedCameraHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("X-API-Key") != "cam-secret":
            self.send_response(401)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


class _IrHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("X-API-Key") != "ir-secret":
            self.send_response(401)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


class _IncompleteWebSocketHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        # 101 だが Upgrade / Connection が無い。
        self.send_response(101)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        return


class _RedirectTargetHandler(BaseHTTPRequestHandler):
    seen_keys: ClassVar[list[str]] = []

    def do_GET(self) -> None:  # noqa: N802
        _RedirectTargetHandler.seen_keys.append(self.headers.get("X-API-Key", ""))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


class _RedirectSourceHandler(BaseHTTPRequestHandler):
    target = ""

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(302)
        self.send_header("Location", self.target)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        return


class _OddStatusWebSocketHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.wfile.write(b"HTTP/1.1 Evil-Injected Text\r\n\r\n")
        self.wfile.flush()

    def log_message(self, *args: object) -> None:
        return


class _BearerWebSocketHandler(BaseHTTPRequestHandler):
    expected_authorization = ""

    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("Authorization") != self.expected_authorization:
            self.send_response(401)
            self.end_headers()
            return
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(
            hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()
        ).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        return


class _WebSocketHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("X-API-Key") == "secret":
            key = self.headers.get("Sec-WebSocket-Key", "")
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
                ).digest()
            ).decode()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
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

    def test_camera_with_api_key(self) -> None:
        server, port, _ = _serve(_KeyedCameraHandler)
        try:
            ok = network.check_camera(
                f"http://127.0.0.1:{port}", api_key="cam-secret"
            )
            missing = network.check_camera(f"http://127.0.0.1:{port}")
        finally:
            server.shutdown()
        self.assertEqual(ok.status, network.OK)
        self.assertEqual(missing.status, network.NG)

    def test_camera_error_has_no_raw_exception(self) -> None:
        result = network.check_camera(
            f"http://127.0.0.1:{_unused_port()}", timeout=0.3
        )
        self.assertEqual(result.status, network.NG)
        self.assertNotIn("Connection refused", result.detail)
        self.assertNotIn("urlopen", result.detail)

    def test_camera_detail_does_not_contain_url(self) -> None:
        result = network.check_camera(
            f"http://127.0.0.1:{_unused_port()}/?token=secret-token", timeout=0.3
        )
        self.assertNotIn("secret-token", result.detail)
        self.assertNotIn("127.0.0.1", result.detail)

    def test_camera_rejects_credentials_in_url(self) -> None:
        result = network.check_camera("http://user:pass@127.0.0.1:9/")
        self.assertEqual(result.status, network.NG)
        self.assertIn("資格情報", result.detail)
        self.assertNotIn("pass", result.detail)

    def test_camera_rejects_query_url(self) -> None:
        result = network.check_camera("http://127.0.0.1:9/?key=secret")
        self.assertEqual(result.status, network.NG)
        self.assertIn("クエリ", result.detail)
        self.assertNotIn("secret", result.detail)

    def test_camera_does_not_forward_key_on_redirect(self) -> None:
        target, target_port, _ = _serve(_RedirectTargetHandler)
        _RedirectSourceHandler.target = f"http://127.0.0.1:{target_port}/health"
        source, source_port, _ = _serve(_RedirectSourceHandler)
        _RedirectTargetHandler.seen_keys.clear()
        try:
            result = network.check_camera(
                f"http://127.0.0.1:{source_port}", api_key="cam-secret"
            )
        finally:
            source.shutdown()
            target.shutdown()
        self.assertEqual(result.status, network.NG)
        self.assertIn("リダイレクト", result.detail)
        self.assertNotIn("cam-secret", _RedirectTargetHandler.seen_keys)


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


class _SlowWebSocketHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(
            hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()
        ).decode()
        # 正常な 101 を、複数の write に分けて返す。
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\n")
        self.wfile.write(b"Upgrade: websocket\r\n")
        self.wfile.flush()
        time.sleep(0.1)
        self.wfile.write(b"Connection: Upgrade\r\n")
        self.wfile.write(f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode())
        self.wfile.flush()

    def log_message(self, *args: object) -> None:
        return


class RouteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.venue = network.InterfaceRoutes(
            "wlan0", ("10.0.0.5",), ("10.0.0.1",)
        )
        self.lan = network.InterfaceRoutes(
            "lan0", ("192.168.10.20",), ()
        )
        self.local_ip = "10.0.0.5"

    def test_single_venue_route_is_ok(self) -> None:
        result = network.evaluate_routes([self.venue, self.lan], self.local_ip, True)
        self.assertEqual(result.status, network.OK)
        self.assertIn("wlan0", result.detail)

    def test_duplicate_default_routes_are_ng(self) -> None:
        other = network.InterfaceRoutes("usb0", ("10.0.1.5",), ("10.0.1.1",))
        result = network.evaluate_routes(
            [self.venue, other], self.local_ip, True
        )
        self.assertEqual(result.status, network.NG)
        self.assertIn("複数", result.detail)

    def test_lan_gateway_remaining_is_ng(self) -> None:
        lan_with_gateway = network.InterfaceRoutes(
            "lan0", ("192.168.10.20",), ("192.168.10.1",)
        )
        result = network.evaluate_routes(
            [self.venue, lan_with_gateway], self.local_ip, True
        )
        self.assertEqual(result.status, network.NG)

    def test_internet_fails_with_lan_gateway(self) -> None:
        lan_with_gateway = network.InterfaceRoutes(
            "lan0", ("192.168.10.20",), ("192.168.10.1",)
        )
        result = network.evaluate_routes([lan_with_gateway], None, False)
        self.assertEqual(result.status, network.NG)
        self.assertIn("LAN 側", result.detail)

    def test_unknown_without_gateways(self) -> None:
        result = network.evaluate_routes([], None, False)
        self.assertEqual(result.status, network.UNKNOWN)

    def test_unknown_without_local_ip(self) -> None:
        result = network.evaluate_routes([self.venue], None, True)
        self.assertEqual(result.status, network.UNKNOWN)

    def test_unknown_when_exit_interface_not_found(self) -> None:
        result = network.evaluate_routes([self.venue], "10.9.9.9", True)
        self.assertEqual(result.status, network.UNKNOWN)

    def test_exit_interface_without_gateway_is_ng(self) -> None:
        no_gateway = network.InterfaceRoutes("wlan0", ("10.0.0.5",), ())
        result = network.evaluate_routes(
            [no_gateway, network.InterfaceRoutes("lan0", ("10.1.0.2",), ("10.1.0.1",))],
            self.local_ip,
            True,
        )
        self.assertEqual(result.status, network.NG)

    def test_parse_linux_interfaces(self) -> None:
        address_output = (
            "2: wlan0: <BROADCAST,MULTICAST,UP> mtu 1500\n"
            "    inet 10.0.0.5/24 brd 10.0.0.255 scope global wlan0\n"
            "3: lan0: <BROADCAST> mtu 1500\n"
            "    inet 192.168.10.20/24 brd 192.168.10.255 scope global lan0\n"
        )
        route_output = "default via 10.0.0.1 dev wlan0 proto dhcp metric 600\n"

        def runner(command: list[str]) -> str:
            return address_output if command[:2] == ["ip", "-4"] else route_output

        interfaces = network.collect_interfaces(
            platform_name="linux", runner=runner
        )
        names = {item.name: item for item in interfaces}
        self.assertEqual(names["wlan0"].addresses, ("10.0.0.5",))
        self.assertEqual(names["wlan0"].gateways, ("10.0.0.1",))
        self.assertEqual(names["wlan0"].networks, ("10.0.0.0/24",))
        self.assertEqual(names["lan0"].gateways, ())

    def test_parse_macos_interfaces(self) -> None:
        address_output = (
            "en0: flags=8863<UP> mtu 1500\n"
            "    inet 10.0.0.5 netmask 0xffffff00 broadcast 10.0.0.255\n"
        )
        route_output = (
            "Destination Gateway Flags Netif Expire\n"
            "default 10.0.0.1 UGScg en0\n"
        )

        def runner(command: list[str]) -> str:
            return address_output if command[0] == "ifconfig" else route_output

        interfaces = network.collect_interfaces(
            platform_name="darwin", runner=runner
        )
        self.assertEqual(interfaces[0].name, "en0")
        self.assertEqual(interfaces[0].gateways, ("10.0.0.1",))
        self.assertEqual(interfaces[0].networks, ("10.0.0.0/24",))

    def test_parse_windows_interfaces(self) -> None:
        output = (
            "Wireless LAN adapter Wi-Fi:\n"
            "   IPv4 Address. . . . . . . . . . . : 10.0.0.5\n"
            "   Default Gateway . . . . . . . . . : 10.0.0.1\n"
            "Ethernet adapter LAN:\n"
            "   IPv4 Address. . . . . . . . . . . : 192.168.10.20\n"
            "   Default Gateway . . . . . . . . . :\n"
        )
        interfaces = network.collect_interfaces(
            platform_name="win32", runner=lambda _: output
        )
        names = {item.name: item for item in interfaces}
        self.assertEqual(names["Wi-Fi"].gateways, ("10.0.0.1",))
        self.assertEqual(names["LAN"].gateways, ())

    def test_parse_windows_ipv6_gateway_continuation(self) -> None:
        output = (
            "Wireless LAN adapter Wi-Fi:\n"
            "   IPv4 Address. . . . . . . . . . . : 10.0.0.5\n"
            "   Subnet Mask . . . . . . . . . . . : 255.255.255.0\n"
            "   Default Gateway . . . . . . . . . : fe80::1%12\n"
            "                                       10.0.0.1\n"
            "   DNS Servers . . . . . . . . . . . : 10.0.0.1\n"
        )
        interfaces = network.collect_interfaces(
            platform_name="win32", runner=lambda _: output
        )
        names = {item.name: item for item in interfaces}
        self.assertEqual(names["Wi-Fi"].gateways, ("10.0.0.1",))
        self.assertEqual(names["Wi-Fi"].networks, ("10.0.0.0/24",))

    def test_overlapping_subnets_are_ng(self) -> None:
        first = network.InterfaceRoutes(
            "wlan0", ("10.0.0.5",), ("10.0.0.1",), ("10.0.0.0/24",)
        )
        second = network.InterfaceRoutes(
            "lan0", ("10.0.0.20",), (), ("10.0.0.0/24",)
        )
        result = network.evaluate_routes([first, second], "10.0.0.5", True)
        self.assertEqual(result.status, network.NG)
        self.assertIn("重な", result.detail)

    def test_exit_address_in_lan_prefix_is_ng(self) -> None:
        venue = network.InterfaceRoutes(
            "wlan0", ("192.168.10.5",), ("192.168.10.1",), ("192.168.10.0/24",)
        )
        result = network.evaluate_routes([venue], "192.168.10.5", True)
        self.assertEqual(result.status, network.NG)
        self.assertIn("LAN 側", result.detail)

    def test_address_collisions_ok(self) -> None:
        venue = network.InterfaceRoutes(
            "wlan0", ("10.0.0.5",), ("10.0.0.1",), ("10.0.0.0/24",)
        )
        lan = network.InterfaceRoutes(
            "lan0", ("192.168.10.20",), (), ("192.168.10.0/24",)
        )
        result = network.evaluate_address_collisions(
            [venue, lan], "10.0.0.5"
        )
        self.assertEqual(result.status, network.OK)

    def test_address_collisions_unknown_without_data(self) -> None:
        result = network.evaluate_address_collisions([], None)
        self.assertEqual(result.status, network.UNKNOWN)

    def test_camera_key_to_public_http_is_refused(self) -> None:
        result = network.check_camera("http://example.com", api_key="secret")
        self.assertEqual(result.status, network.NG)
        self.assertIn("平文", result.detail)

    def test_ir_key_to_public_http_is_refused(self) -> None:
        result = network.check_ir("http://example.com", api_key="secret")
        self.assertEqual(result.status, network.NG)
        self.assertIn("平文", result.detail)


class WebSocketCheckTest(unittest.TestCase):
    def test_make_ws_token_format_and_signature(self) -> None:
        token = network.make_ws_token("k1", "secret", now=1_700_000_000)

        exp = 1_700_000_000 + 300
        expected = "v1.k1." + str(exp) + "." + __import__("hmac").new(
            b"secret", f"v1.k1.{exp}".encode(), __import__("hashlib").sha256
        ).hexdigest()
        self.assertEqual(token, expected)
        self.assertEqual(token.split(".")[0], "v1")

    def test_make_ws_token_rejects_invalid_input(self) -> None:
        with self.assertRaises(ValueError):
            network.make_ws_token("K1", "secret")
        with self.assertRaises(ValueError):
            network.make_ws_token("k1", "")

    def test_ws_accepts_bearer_token(self) -> None:
        token = network.make_ws_token("k1", "secret")
        _BearerWebSocketHandler.expected_authorization = f"Bearer {token}"
        server, port, _ = _serve(_BearerWebSocketHandler)
        try:
            result = network.check_ws(
                f"ws://127.0.0.1:{port}/ws/frames", token=token
            )
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

    def test_ws_rejects_wrong_token(self) -> None:
        _BearerWebSocketHandler.expected_authorization = "Bearer good"
        server, port, _ = _serve(_BearerWebSocketHandler)
        try:
            result = network.check_ws(
                f"ws://127.0.0.1:{port}/ws/frames", token="wrong"
            )
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.NG)
        self.assertIn("401", result.detail)
        self.assertNotIn("wrong", result.detail)

    def test_ws_token_takes_precedence_over_api_key(self) -> None:
        token = network.make_ws_token("k1", "secret")
        _BearerWebSocketHandler.expected_authorization = f"Bearer {token}"
        server, port, _ = _serve(_BearerWebSocketHandler)
        try:
            result = network.check_ws(
                f"ws://127.0.0.1:{port}/ws/frames",
                token=token,
                api_key="legacy-key",
            )
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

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

    def test_ws_accepts_headers_split_across_reads(self) -> None:
        server, port, _ = _serve(_SlowWebSocketHandler)
        try:
            result = network.check_ws(f"ws://127.0.0.1:{port}/ws/frames")
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.OK)

    def test_ws_rejects_plain_ws_for_remote_host(self) -> None:
        result = network.check_ws("ws://example.com/ws/frames")
        self.assertEqual(result.status, network.NG)

    def test_ws_incomplete_handshake_is_ng(self) -> None:
        server, port, _ = _serve(_IncompleteWebSocketHandler)
        try:
            result = network.check_ws(f"ws://127.0.0.1:{port}/ws/frames")
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.NG)

    def test_ws_unreachable(self) -> None:
        result = network.check_ws(
            f"ws://127.0.0.1:{_unused_port()}/ws/frames", timeout=0.3
        )
        self.assertEqual(result.status, network.NG)

    def test_ws_rejects_query_url(self) -> None:
        result = network.check_ws("wss://example.com/ws/frames?key=secret")
        self.assertEqual(result.status, network.NG)
        self.assertIn("クエリ", result.detail)
        self.assertNotIn("secret", result.detail)

    def test_ws_rejects_non_numeric_status(self) -> None:
        server, port, _ = _serve(_OddStatusWebSocketHandler)
        try:
            result = network.check_ws(f"ws://127.0.0.1:{port}/ws/frames")
        finally:
            server.shutdown()
        self.assertEqual(result.status, network.NG)
        self.assertNotIn("Evil", result.detail)


class IrCheckTest(unittest.TestCase):
    def test_ir_health_ok_with_key(self) -> None:
        server, port, _ = _serve(_IrHandler)
        try:
            ok = network.check_ir(
                f"http://127.0.0.1:{port}", api_key="ir-secret"
            )
            missing = network.check_ir(f"http://127.0.0.1:{port}")
        finally:
            server.shutdown()
        self.assertEqual(ok.status, network.OK)
        self.assertEqual(missing.status, network.NG)
        self.assertIn("401", missing.detail)

    def test_ir_unreachable(self) -> None:
        result = network.check_ir(
            f"http://127.0.0.1:{_unused_port()}", timeout=0.3
        )
        self.assertEqual(result.status, network.NG)

    def test_ir_rejects_query_url(self) -> None:
        result = network.check_ir("http://127.0.0.1:9/?key=secret")
        self.assertEqual(result.status, network.NG)
        self.assertIn("クエリ", result.detail)

    def test_ir_does_not_forward_key_on_redirect(self) -> None:
        target, target_port, _ = _serve(_RedirectTargetHandler)
        _RedirectSourceHandler.target = f"http://127.0.0.1:{target_port}/api/health"
        source, source_port, _ = _serve(_RedirectSourceHandler)
        _RedirectTargetHandler.seen_keys.clear()
        try:
            result = network.check_ir(
                f"http://127.0.0.1:{source_port}", api_key="ir-secret"
            )
        finally:
            source.shutdown()
            target.shutdown()
        self.assertEqual(result.status, network.NG)
        self.assertNotIn("ir-secret", _RedirectTargetHandler.seen_keys)


class MainTest(unittest.TestCase):
    def test_exit_code_zero_when_no_ng(self) -> None:
        with mock.patch.object(network, "check_camera", return_value=network.CheckResult("camera", network.OK, "ok")), \
             mock.patch.object(network, "check_internet", return_value=network.CheckResult("internet", network.OK, "ok")), \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            code = network.main(["--camera-url", "http://camera"])
        self.assertEqual(code, 0)

    def test_env_api_key_fallbacks(self) -> None:
        env = {
            "CAMERA_API_KEY": "cam-env",
            "IR_CONTROLLER_API_KEY": "ir-env",
            "CLOUD_API_KEY": "ws-env",
        }
        ok = network.CheckResult("x", network.OK, "ok")
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(network, "check_camera", return_value=ok) as camera, \
             mock.patch.object(network, "check_internet", return_value=ok), \
             mock.patch.object(network, "check_ir", return_value=ok) as ir, \
             mock.patch.object(network, "check_ws", return_value=ok) as ws, \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            network.main(
                [
                    "--camera-url",
                    "http://camera",
                    "--ir-url",
                    "http://ir",
                    "--ws-url",
                    "ws://localhost/ws/frames",
                ]
            )
        self.assertEqual(camera.call_args.kwargs["api_key"], "cam-env")
        self.assertEqual(ir.call_args.kwargs["api_key"], "ir-env")
        self.assertEqual(ws.call_args.kwargs["api_key"], "ws-env")

    def test_exit_code_one_when_camera_ng(self) -> None:
        with mock.patch.object(network, "check_camera", return_value=network.CheckResult("camera", network.NG, "down")), \
             mock.patch.object(network, "check_internet", return_value=network.CheckResult("internet", network.OK, "ok")), \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            code = network.main(["--camera-url", "http://camera"])
        self.assertEqual(code, 1)


class MainTokenTest(unittest.TestCase):
    def test_env_token_is_used(self) -> None:
        ok = network.CheckResult("x", network.OK, "ok")
        env = {"VENUE_WS_TOKEN": "v1.k1.123.sig"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(network, "check_camera", return_value=ok), \
             mock.patch.object(network, "check_internet", return_value=ok), \
             mock.patch.object(network, "check_ws", return_value=ok) as ws, \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            code = network.main(
                ["--camera-url", "http://camera", "--ws-url", "ws://localhost/ws/frames"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(ws.call_args.kwargs["token"], "v1.k1.123.sig")

    def test_explicit_token_ignores_partial_kid_setting(self) -> None:
        ok = network.CheckResult("x", network.OK, "ok")
        env = {"VENUE_WS_TOKEN": "v1.k1.123.sig", "VENUE_WS_KID": "k1"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(network, "check_camera", return_value=ok), \
             mock.patch.object(network, "check_internet", return_value=ok), \
             mock.patch.object(network, "check_ws", return_value=ok) as ws, \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            code = network.main(
                ["--camera-url", "http://camera", "--ws-url", "ws://localhost/ws/frames"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(ws.call_args.kwargs["token"], "v1.k1.123.sig")

    def test_kid_and_secret_generate_token(self) -> None:
        ok = network.CheckResult("x", network.OK, "ok")
        env = {"VENUE_WS_KID": "k1", "VENUE_WS_SECRET": "top-secret"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(network, "check_camera", return_value=ok), \
             mock.patch.object(network, "check_internet", return_value=ok), \
             mock.patch.object(network, "check_ws", return_value=ok) as ws, \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None):
            code = network.main(
                ["--camera-url", "http://camera", "--ws-url", "ws://localhost/ws/frames"]
            )
        self.assertEqual(code, 0)
        token = ws.call_args.kwargs["token"]
        self.assertTrue(token.startswith("v1.k1."))
        self.assertEqual(len(token.split(".")), 4)

    def test_legacy_api_key_warns_but_still_used(self) -> None:
        ok = network.CheckResult("x", network.OK, "ok")
        env = {"CLOUD_API_KEY": "legacy-key"}
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(network, "check_camera", return_value=ok), \
             mock.patch.object(network, "check_internet", return_value=ok), \
             mock.patch.object(network, "check_ws", return_value=ok) as ws, \
             mock.patch.object(network, "collect_interfaces", return_value=[]), \
             mock.patch.object(network, "internet_local_ip", return_value=None), \
             contextlib.redirect_stderr(stderr):
            code = network.main(
                ["--camera-url", "http://camera", "--ws-url", "ws://localhost/ws/frames"]
            )
        self.assertEqual(code, 0)
        self.assertIn("非推奨", stderr.getvalue())
        self.assertEqual(ws.call_args.kwargs["api_key"], "legacy-key")

    def test_kid_without_secret_is_an_error(self) -> None:
        env = {"VENUE_WS_KID": "k1"}
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(stderr):
            code = network.main(["--camera-url", "http://camera"])
        self.assertEqual(code, 1)
        self.assertNotIn("k1", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
