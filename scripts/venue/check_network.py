#!/usr/bin/env python3
"""会場ネットワークの確認（カメラ・インターネット・既定ゲートウェイ・WSS）。

Windows / macOS / Linux で動く標準ライブラリ中心のスクリプト。ネットワークを
変更せず、確認だけを行う。

実行例:
    python scripts/venue/check_network.py \\
        --camera-url http://192.168.10.106 \\
        --internet-url https://www.google.com \\
        --ws-url wss://<認識の URL>/ws/frames

    # 鍵は URL に入れず、環境変数か引数で渡す（ログには出さない）
    set VENUE_CAMERA_API_KEY=...    # カメラの X-API-Key（必要な場合）
    set VENUE_IR_API_KEY=...        # 赤外線コントローラーの X-API-Key
    set VENUE_WS_API_KEY=...        # クラウド認識の X-API-Key
    # macOS / Linux は export

終了コード: 0=NG なし / 1=NG あり。未確認（URL 未指定・判定不能）は合否に含めない。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import socket
import ssl
import subprocess
import sys
import urllib.error
import unicodedata
import urllib.request
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

OK = "OK"
NG = "NG"
UNKNOWN = "未確認"

# 会場のルーター（LAN 側）や ICS が使う住所。インターネットの出口に使われていたら異常。
DEFAULT_LAN_PREFIXES = ("192.168.10.", "192.168.137.")
DEFAULT_TIMEOUT = 5.0
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    detail: str


def _classify_network_error(exc: BaseException) -> str:
    """例外の文字列を出さず、種類だけを日本語にする（住所・URL を漏らさない）。"""
    if isinstance(exc, socket.gaierror):
        return "名前解決に失敗"
    if isinstance(exc, ssl.SSLError):
        return "TLS エラー"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "タイムアウト"
    if isinstance(exc, ConnectionRefusedError):
        return "接続を拒否された"
    if isinstance(exc, ConnectionResetError):
        return "接続が切れた"
    return "接続エラー"


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    if exc.code == 401:
        return "HTTP 401（到達したが鍵が違う・未設定）"
    return f"HTTP {exc.code}"


def _is_loopback(host: str) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


def check_camera(
    camera_url: str,
    *,
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    base = camera_url.rstrip("/")
    url = base if base.endswith("/health") else f"{base}/health"
    request = urllib.request.Request(url)
    if api_key:
        # 鍵は URL に入れない（設計 §9-2）。ログにも出さない。
        request.add_header("X-API-Key", api_key)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        return CheckResult("カメラ /health", NG, _http_error_detail(exc))
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return CheckResult("カメラ /health", NG, _classify_network_error(reason))
    if status != 200:
        return CheckResult("カメラ /health", NG, f"HTTP {status}")
    return CheckResult("カメラ /health", OK, "HTTP 200")


def check_internet(
    internet_url: str, timeout: float = DEFAULT_TIMEOUT
) -> CheckResult:
    parts = urlsplit(internet_url)
    scheme = parts.scheme.lower()
    if scheme != "https" and not (
        scheme == "http" and _is_loopback(parts.hostname or "")
    ):
        return CheckResult("インターネット（HTTPS）", NG, "HTTPS の URL を指定してください")
    try:
        with urllib.request.urlopen(internet_url, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        return CheckResult("インターネット（HTTPS）", NG, _http_error_detail(exc))
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return CheckResult("インターネット（HTTPS）", NG, _classify_network_error(reason))
    if not 200 <= status < 400:
        return CheckResult("インターネット（HTTPS）", NG, f"HTTP {status}")
    return CheckResult("インターネット（HTTPS）", OK, f"HTTP {status}")


def _run_gateway_command(command: list[str]) -> str:
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return result.stdout


def default_gateways(
    *,
    platform_name: str | None = None,
    runner: Callable[[list[str]], str] = _run_gateway_command,
) -> list[str]:
    """既定ゲートウェイの住所を取る（取れなければ空）。"""
    system = (platform_name or sys.platform).lower()
    gateways: list[str] = []
    try:
        if system.startswith("win"):
            output = runner(["ipconfig"])
            for match in re.finditer(
                r"(?:Default Gateway|デフォルト ゲートウェイ)[^:：]*[:：]\s*([0-9.]+)",
                output,
            ):
                gateways.append(match.group(1))
        elif system == "darwin":
            output = runner(["route", "-n", "get", "default"])
            match = re.search(r"gateway:\s*([0-9.]+)", output)
            if match:
                gateways.append(match.group(1))
        else:
            output = runner(["ip", "route", "show", "default"])
            for match in re.finditer(r"default via ([0-9.]+)", output):
                gateways.append(match.group(1))
    except (OSError, subprocess.SubprocessError):
        return []
    seen: list[str] = []
    for gateway in gateways:
        if gateway not in seen:
            seen.append(gateway)
    return seen


def evaluate_gateway(
    gateways: list[str],
    internet_ok: bool,
    lan_prefixes: tuple[str, ...] = DEFAULT_LAN_PREFIXES,
) -> CheckResult:
    """インターネットの出口が会場側か（LAN 側の既定ゲートウェイでないか）を判定する。"""
    detail = ", ".join(gateways) if gateways else "取得できません"
    if not gateways:
        # 経路が分からないまま OK にしない。
        return CheckResult("既定ゲートウェイ", UNKNOWN, "既定ゲートウェイを取得できません")
    lan_side = [g for g in gateways if g.startswith(lan_prefixes)]
    if len(gateways) > 1:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"既定ルートが複数ある（{detail}）。LAN 側の経路が残っていないか",
        )
    if lan_side:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"既定ゲートウェイが LAN 側（{detail}）。会場側を出口にする",
        )
    if internet_ok:
        return CheckResult("既定ゲートウェイ", OK, f"{detail}（会場側の出口）")
    if lan_side:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"インターネット不可。LAN 側（{', '.join(lan_side)}）が出口の可能性",
        )
    return CheckResult(
        "既定ゲートウェイ", NG, f"インターネット不可（既定ゲートウェイ {detail}）"
    )


def check_ir(
    ir_url: str,
    *,
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    """赤外線コントローラーの /api/health（読み取りのみ）。鍵はヘッダーで渡す。"""
    base = ir_url.rstrip("/")
    url = base if base.endswith("/api/health") else f"{base}/api/health"
    request = urllib.request.Request(url)
    if api_key:
        request.add_header("X-API-Key", api_key)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return CheckResult(
                "赤外線 /api/health", NG, "HTTP 401（到達したが鍵が違う・未設定）"
            )
        return CheckResult("赤外線 /api/health", NG, f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return CheckResult("赤外線 /api/health", NG, _classify_network_error(reason))
    if status != 200:
        return CheckResult("赤外線 /api/health", NG, f"HTTP {status}")
    return CheckResult("赤外線 /api/health", OK, "HTTP 200")


def check_ws(
    ws_url: str,
    *,
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    """WSS のハンドシェイクだけを試す（フレームは送らない。鍵はログに出さない）。"""
    parts = urlsplit(ws_url)
    if parts.scheme not in {"ws", "wss"}:
        return CheckResult("クラウド認識（WSS）", NG, "ws:// または wss:// を指定してください")
    host = parts.hostname
    if not host:
        return CheckResult("クラウド認識（WSS）", NG, "URL にホストがありません")
    if parts.scheme == "ws" and not _is_loopback(host):
        # クラウドへは TLS（wss）だけ。平文で鍵を流さない。
        return CheckResult("クラウド認識（WSS）", NG, "ws:// ではなく wss:// を指定してください")
    port = parts.port or (443 if parts.scheme == "wss" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    key = base64.b64encode(os.urandom(16)).decode()
    headers = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if api_key:
        headers.append(f"X-API-Key: {api_key}")
    request = ("\r\n".join(headers) + "\r\n\r\n").encode()
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        if parts.scheme == "wss":
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
        with sock:
            sock.sendall(request)
            response = sock.recv(512).decode("utf-8", "replace")
    except (OSError, ssl.SSLError, TimeoutError) as exc:
        return CheckResult("クラウド認識（WSS）", NG, _classify_network_error(exc))
    lines = response.split("\r\n") if response else []
    first = lines[0] if lines else "(応答なし)"
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()
    if " 101 " in f" {first} ":
        expected_accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode()).digest()
        ).decode()
        if headers.get("upgrade", "").lower() != "websocket" or "upgrade" not in headers.get(
            "connection", ""
        ).lower():
            return CheckResult(
                "クラウド認識（WSS）", NG, "HTTP 101 だが WebSocket のヘッダーが不完全"
            )
        if headers.get("sec-websocket-accept") != expected_accept:
            return CheckResult(
                "クラウド認識（WSS）", NG, "HTTP 101 だが Sec-WebSocket-Accept が不一致"
            )
        return CheckResult("クラウド認識（WSS）", OK, "HTTP 101（ハンドシェイク成功）")
    if " 401 " in f" {first} ":
        return CheckResult("クラウド認識（WSS）", NG, "HTTP 401（鍵の不一致）")
    code = first.split(" ")[1] if len(first.split(" ")) > 1 else "?"
    return CheckResult("クラウド認識（WSS）", NG, f"HTTP {code}（ハンドシェイク失敗）")


def _display_width(text: str) -> int:
    """日本語（全角）を 2 桁として数える。"""
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
    )


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def print_table(results: list[CheckResult]) -> None:
    name_width = max([_display_width("項目"), *(_display_width(r.name) for r in results)])
    status_width = max([_display_width("結果"), *(_display_width(r.status) for r in results)])
    print(f"{_pad('項目', name_width)}  {_pad('結果', status_width)}  詳細")
    print("-" * (name_width + status_width + 30))
    for result in results:
        print(
            f"{_pad(result.name, name_width)}  "
            f"{_pad(result.status, status_width)}  {result.detail}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--camera-url",
        default=os.environ.get("VENUE_CAMERA_URL", ""),
        help="カメラのベース URL（例: http://192.168.10.106）。/health は自動で付けます",
    )
    parser.add_argument(
        "--internet-url",
        default=os.environ.get("VENUE_INTERNET_URL", "https://www.google.com"),
        help="インターネット確認の HTTPS URL",
    )
    parser.add_argument(
        "--ir-url",
        default=os.environ.get("VENUE_IR_URL", ""),
        help="赤外線コントローラーの URL（GET /api/health）。未指定なら未確認",
    )
    parser.add_argument(
        "--ir-api-key",
        default=os.environ.get("VENUE_IR_API_KEY", ""),
        help="赤外線の X-API-Key（環境変数推奨。ログには出しません）",
    )
    parser.add_argument(
        "--ws-url",
        default=os.environ.get("VENUE_WS_URL", ""),
        help="クラウド認識の WebSocket URL（wss://.../ws/frames）。未指定なら未確認",
    )
    parser.add_argument(
        "--camera-api-key",
        default=os.environ.get("VENUE_CAMERA_API_KEY", ""),
        help="カメラの X-API-Key（環境変数推奨。ログには出しません）",
    )
    parser.add_argument(
        "--ws-api-key",
        default=os.environ.get("VENUE_WS_API_KEY", ""),
        help="WSS の X-API-Key（環境変数推奨。ログには出しません）",
    )
    parser.add_argument(
        "--lan-prefix",
        action="append",
        default=None,
        help="LAN 側とみなす住所の接頭辞（複数可。既定: 192.168.10., 192.168.137.）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    if not args.camera_url:
        print("NG: --camera-url（または VENUE_CAMERA_URL）が必要です", file=sys.stderr)
        return 1

    camera = check_camera(
        args.camera_url, api_key=args.camera_api_key, timeout=args.timeout
    )
    internet = check_internet(args.internet_url, args.timeout)
    gateways = default_gateways()
    gateway = evaluate_gateway(
        gateways,
        internet.status == OK,
        tuple(args.lan_prefix or DEFAULT_LAN_PREFIXES),
    )
    if args.ws_url:
        ws = check_ws(args.ws_url, api_key=args.ws_api_key, timeout=args.timeout)
    else:
        ws = CheckResult("クラウド認識（WSS）", UNKNOWN, "URL 未指定（--ws-url）")

    if args.ir_url:
        ir = check_ir(args.ir_url, api_key=args.ir_api_key, timeout=args.timeout)
    else:
        ir = CheckResult("赤外線 /api/health", UNKNOWN, "URL 未指定（--ir-url）")

    results = [camera, internet, gateway, ir, ws]
    print()
    print_table(results)
    print()
    if any(result.status == NG for result in results):
        print("NG があります。上の詳細を確認してください。", file=sys.stderr)
        return 1
    print("NG はありません（未確認は残っています）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
