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
    set CAMERA_API_KEY=...             # カメラの X-API-Key（VENUE_CAMERA_API_KEY も可）
    set IR_CONTROLLER_API_KEY=...      # 赤外線の X-API-Key（VENUE_IR_API_KEY も可）

    # クラウド認識は HMAC トークン（v1.<kid>.<exp>.<sig>）を使う。次のどちらか:
    set VENUE_WS_TOKEN=...             # 発行済みの Bearer トークン
    set VENUE_WS_KID=...               # kid と秘密から自動生成する場合
    set VENUE_WS_SECRET=...
    # 旧 X-API-Key は互換のため残るが非推奨:
    set CLOUD_API_KEY=...              # （VENUE_WS_API_KEY も可）
    # macOS / Linux は export

終了コード: 0=NG なし / 1=NG あり。未確認（URL 未指定・判定不能）は合否に含めない。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import sys
import time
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
    if exc.code in {301, 302, 303, 307, 308}:
        return _redirect_detail(exc.code)
    return f"HTTP {exc.code}"


def _is_loopback(host: str) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


def _is_private_destination(host: str) -> bool:
    """鍵を送ってよい宛先か（loopback・私有・リンクローカルだけ）。"""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    if not addresses:
        return False
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if not (ip.is_loopback or ip.is_private or ip.is_link_local):
            return False
    return True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """リダイレクトを追わない（X-API-Key を別の宛先へ転送しない）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _reject_unsafe_url(parts, name: str) -> CheckResult | None:
    """資格情報・クエリ付き URL は送信前に拒否する（鍵を URL に出さない）。"""
    if parts.username or parts.password:
        return CheckResult(
            name, NG, "URL に資格情報（ユーザー名・パスワード）を付けないでください"
        )
    if parts.query:
        return CheckResult(name, NG, "URL にクエリ（?key=... など）を付けないでください")
    return None


def _open_without_redirect(request, timeout: float):
    opener = urllib.request.build_opener(_NoRedirectHandler())
    return opener.open(request, timeout=timeout)


def _redirect_detail(code: int) -> str:
    return f"HTTP {code}（リダイレクト。鍵は転送しない）"


def check_camera(
    camera_url: str,
    *,
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    base = camera_url.rstrip("/")
    url = base if base.endswith("/health") else f"{base}/health"
    parts = urlsplit(url)
    unsafe = _reject_unsafe_url(parts, "カメラ /health")
    if unsafe is not None:
        return unsafe
    if api_key and (parts.scheme != "https" and not _is_private_destination(parts.hostname or "")):
        # 平文で公開先へ鍵を送らない。URL にも鍵を入れない。
        return CheckResult(
            "カメラ /health",
            NG,
            "鍵を平文で送らない宛先です（https か LAN 内の URL を指定）",
        )
    request = urllib.request.Request(url)
    if api_key:
        # 鍵は URL に入れず、ヘッダーで渡す（設計 §9-2）。ログにも出さない。
        request.add_header("X-API-Key", api_key)
    try:
        with _open_without_redirect(request, timeout) as response:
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


@dataclass(frozen=True)
class InterfaceRoutes:
    """1 つのネットワークインターフェースの住所・既定ゲートウェイ・住所範囲。"""

    name: str
    addresses: tuple[str, ...] = ()
    gateways: tuple[str, ...] = ()
    networks: tuple[str, ...] = ()


def _run_command(command: list[str]) -> str:
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return result.stdout


def collect_interfaces(
    *,
    platform_name: str | None = None,
    runner: Callable[[list[str]], str] = _run_command,
) -> list[InterfaceRoutes]:
    """OS ごとに、インターフェースごとの IPv4 住所と既定ゲートウェイを取る。"""
    system = (platform_name or sys.platform).lower()
    try:
        if system.startswith("win"):
            return _parse_windows_ipconfig(runner(["ipconfig"]))
        if system == "darwin":
            return _parse_macos(
                runner(["ifconfig"]), runner(["netstat", "-rn"])
            )
        return _parse_linux(
            runner(["ip", "-4", "addr", "show"]),
            runner(["ip", "route", "show", "default"]),
        )
    except (OSError, subprocess.SubprocessError):
        return []


def _add_address(
    found: dict[str, dict[str, list[str]]],
    name: str,
    address: str,
    network: str = "",
) -> None:
    entry = found.setdefault(name, {"addresses": [], "gateways": [], "networks": []})
    if address and address not in entry["addresses"]:
        entry["addresses"].append(address)
    _add_network(found, name, network)


def _add_network(
    found: dict[str, dict[str, list[str]]], name: str, network: str
) -> None:
    entry = found.setdefault(name, {"addresses": [], "gateways": [], "networks": []})
    if network and network not in entry["networks"]:
        entry["networks"].append(network)


def _add_gateway(found: dict[str, dict[str, list[str]]], name: str, gateway: str) -> None:
    entry = found.setdefault(name, {"addresses": [], "gateways": [], "networks": []})
    if gateway and gateway not in entry["gateways"]:
        entry["gateways"].append(gateway)


def _network_from(address: str, prefix: int | str) -> str:
    try:
        return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))
    except ValueError:
        return ""


def _to_interfaces(found: dict[str, dict[str, list[str]]]) -> list[InterfaceRoutes]:
    return [
        InterfaceRoutes(
            name=name,
            addresses=tuple(sorted(data["addresses"])),
            gateways=tuple(sorted(data["gateways"])),
            networks=tuple(sorted(data["networks"])),
        )
        for name, data in found.items()
    ]


def _parse_linux(address_output: str, route_output: str) -> list[InterfaceRoutes]:
    found: dict[str, dict[str, list[str]]] = {}
    current = None
    for line in address_output.splitlines():
        match = re.match(r"^\d+:\s+([^:@]+)[:@]", line)
        if match:
            current = match.group(1).strip()
            continue
        match = re.match(r"^\s+inet\s+([0-9.]+)/(\d+)", line)
        if match and current:
            _add_address(
                found,
                current,
                match.group(1),
                _network_from(match.group(1), match.group(2)),
            )
    for line in route_output.splitlines():
        match = re.search(r"default via ([0-9.]+)(?:\s+dev\s+(\S+))?", line)
        if match:
            _add_gateway(found, match.group(2) or "default", match.group(1))
    return _to_interfaces(found)


def _parse_macos(address_output: str, route_output: str) -> list[InterfaceRoutes]:
    found: dict[str, dict[str, list[str]]] = {}
    current = None
    for line in address_output.splitlines():
        match = re.match(r"^(\w+):\s+flags=", line)
        if match:
            current = match.group(1)
            continue
        match = re.match(
            r"^\s+inet\s+([0-9.]+)\s+netmask\s+(0x[0-9a-fA-F]+)", line
        )
        if match and current:
            mask = int(match.group(2), 16)
            prefix = sum(1 for bit in range(32) if mask & (1 << bit))
            _add_address(
                found,
                current,
                match.group(1),
                _network_from(match.group(1), prefix),
            )
    for line in route_output.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "default":
            _add_gateway(found, fields[-1], fields[1])
    return _to_interfaces(found)


def _is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return True


def _parse_windows_ipconfig(output: str) -> list[InterfaceRoutes]:
    found: dict[str, dict[str, list[str]]] = {}
    current = None
    current_ipv4 = ""
    expect_gateway = False
    for line in output.splitlines():
        header = re.match(r"^[^\s].*adapter\s+(.+):$", line, re.IGNORECASE) or re.match(
            r"^[^\s].*アダプター\s+(.+):$", line
        )
        if header:
            current = header.group(1).strip()
            current_ipv4 = ""
            expect_gateway = False
            continue
        if current is None:
            continue
        stripped = line.strip()
        if expect_gateway:
            # IPv6 ゲートウェイの次の継続行（ラベルなしのインデント行）に
            # IPv4 の既定ゲートウェイが出る。ラベルのある行が来たら終了。
            if stripped and ":" not in stripped and _is_ipv4(stripped):
                _add_gateway(found, current, stripped)
                continue
            expect_gateway = False
        match = re.search(
            r"(?:IPv4 Address|IPv4 アドレス)[^:：]*[:：]\s*([0-9.]+)", line
        )
        if match:
            current_ipv4 = match.group(1)
            _add_address(found, current, current_ipv4)
        match = re.search(
            r"(?:Subnet Mask|サブネット マスク)[^:：]*[:：]\s*([0-9.]+)", line
        )
        if match and current_ipv4:
            network = _network_from(current_ipv4, match.group(1))
            _add_network(found, current, network)
        match = re.search(
            r"(?:Default Gateway|デフォルト ゲートウェイ)[^:：]*[:：]\s*(\S*)", line
        )
        if match:
            value = match.group(1).strip()
            if _is_ipv4(value):
                _add_gateway(found, current, value)
            else:
                # IPv6 だけなら、次の継続行の IPv4 を読む。
                expect_gateway = True
    return _to_interfaces(found)


def internet_local_ip(
    *, target: str = "1.1.1.1", port: int = 443, timeout: float = 2.0
) -> str | None:
    """インターネット向けの通信で使うローカル IPv4（パケットは送らない）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.connect((target, port))
            return sock.getsockname()[0]
    except OSError:
        return None


def _prefix_to_network(prefix: str):
    """'192.168.10.' のような LAN 側の接頭辞を住所範囲にする。"""
    base = prefix.strip().rstrip(".")
    if not base:
        return None
    octets = base.split(".")
    if len(octets) > 4 or not all(
        part.isdigit() and 0 <= int(part) <= 255 for part in octets
    ):
        return None
    padded = ".".join(octets + ["0"] * (4 - len(octets)))
    try:
        return ipaddress.ip_network(f"{padded}/{8 * len(octets)}", strict=False)
    except ValueError:
        return None


def _as_network(value: str):
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None
    if not isinstance(network, ipaddress.IPv4Network):
        return None
    return network


def _find_address_conflicts(
    interfaces: list[InterfaceRoutes],
    lan_prefixes: tuple[str, ...] = DEFAULT_LAN_PREFIXES,
    local_ip: str | None = None,
) -> list[str]:
    """住所の衝突（設計 §8-2(e)）を探す。空なら衝突なし。"""
    conflicts: list[str] = []
    lan_networks = [
        network
        for network in (_prefix_to_network(prefix) for prefix in lan_prefixes)
        if network is not None
    ]

    exit_interface = next(
        (item for item in interfaces if local_ip and local_ip in item.addresses), None
    )
    if exit_interface is not None:
        # LAN 側は 192.168.10.x が正常。会場側（インターネットの出口）が
        # LAN 側の範囲と重なっている場合だけ衝突とする。
        address_conflict = next(
            (
                address
                for address in exit_interface.addresses
                if address.startswith(lan_prefixes)
            ),
            "",
        )
        if address_conflict:
            conflicts.append(
                f"出口 {exit_interface.name} の住所（{address_conflict}）が "
                f"LAN 側の範囲（{', '.join(lan_prefixes)}）と重なる"
            )
        else:
            for value in exit_interface.networks:
                network = _as_network(value)
                if network is None or network.is_loopback or network.is_link_local:
                    continue
                if any(network.overlaps(lan) for lan in lan_networks):
                    conflicts.append(
                        f"出口 {exit_interface.name}（{network}）が LAN 側の範囲と重なる"
                    )
                    break

    with_networks = [item for item in interfaces if item.networks]
    for index, first in enumerate(with_networks):
        for second in with_networks[index + 1:]:
            if first.name == second.name:
                continue
            for first_value in first.networks:
                first_network = _as_network(first_value)
                if first_network is None or first_network.is_loopback or first_network.is_link_local:
                    continue
                for second_value in second.networks:
                    second_network = _as_network(second_value)
                    if second_network is None or second_network.is_link_local:
                        continue
                    if first_network.overlaps(second_network):
                        conflicts.append(
                            f"{first.name}（{first_network}）と "
                            f"{second.name}（{second_network}）が同じ範囲"
                        )
    return list(dict.fromkeys(conflicts))


def evaluate_address_collisions(
    interfaces: list[InterfaceRoutes],
    local_ip: str | None = None,
    lan_prefixes: tuple[str, ...] = DEFAULT_LAN_PREFIXES,
) -> CheckResult:
    """インターフェース間・LAN 側との住所範囲の重なりを見る（設計 §8-2(e)）。"""
    if not any(item.networks for item in interfaces) and not any(
        item.addresses for item in interfaces
    ):
        return CheckResult("住所の衝突", UNKNOWN, "住所の範囲を取得できません")
    conflicts = _find_address_conflicts(interfaces, lan_prefixes, local_ip)
    if conflicts:
        return CheckResult(
            "住所の衝突",
            NG,
            f"{'、'.join(conflicts)}。LAN 側と会場側で同じ範囲を使わない",
        )
    return CheckResult(
        "住所の衝突", OK, "インターフェース間・LAN 側の範囲と重ならない"
    )


def evaluate_routes(
    interfaces: list[InterfaceRoutes],
    local_ip: str | None,
    internet_ok: bool,
    lan_prefixes: tuple[str, ...] = DEFAULT_LAN_PREFIXES,
) -> CheckResult:
    """出口のインターフェースが 1 本で、LAN 側の既定経路が残っていないかを見る。"""
    all_gateways = [gateway for item in interfaces for gateway in item.gateways]
    lan_side = [g for g in all_gateways if g.startswith(lan_prefixes)]
    detail = ", ".join(sorted(set(all_gateways))) or "取得できません"

    conflicts = _find_address_conflicts(interfaces, lan_prefixes, local_ip)
    if conflicts:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"住所の範囲が重なっている（{'、'.join(conflicts)}）。LAN 側と会場側を分ける",
        )

    if not all_gateways:
        return CheckResult("既定ゲートウェイ", UNKNOWN, "既定ゲートウェイを取得できません")
    if len(all_gateways) > 1:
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
    if not internet_ok:
        return CheckResult(
            "既定ゲートウェイ", NG, f"インターネット不可（既定ゲートウェイ {detail}）"
        )
    if not local_ip:
        return CheckResult(
            "既定ゲートウェイ", UNKNOWN, "インターネット向けのローカル IP を取得できません"
        )
    exit_interface = next(
        (item for item in interfaces if local_ip in item.addresses), None
    )
    if exit_interface is None:
        return CheckResult(
            "既定ゲートウェイ",
            UNKNOWN,
            f"出口のインターフェースを特定できません（local {local_ip}）",
        )
    if not exit_interface.gateways:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"出口 {exit_interface.name} に既定ゲートウェイがない",
        )
    others = [
        item.name
        for item in interfaces
        if item.name != exit_interface.name and item.gateways
    ]
    if others:
        return CheckResult(
            "既定ゲートウェイ",
            NG,
            f"会場側（{exit_interface.name}）以外に既定経路がある: {', '.join(others)}",
        )
    return CheckResult(
        "既定ゲートウェイ",
        OK,
        f"{exit_interface.name}（{detail}、会場側の出口）",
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
    parts = urlsplit(url)
    unsafe = _reject_unsafe_url(parts, "赤外線 /api/health")
    if unsafe is not None:
        return unsafe
    if api_key and (parts.scheme != "https" and not _is_private_destination(parts.hostname or "")):
        return CheckResult(
            "赤外線 /api/health",
            NG,
            "鍵を平文で送らない宛先です（https か LAN 内の URL を指定）",
        )
    request = urllib.request.Request(url)
    if api_key:
        request.add_header("X-API-Key", api_key)
    try:
        with _open_without_redirect(request, timeout) as response:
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


TOKEN_KID_PATTERN = re.compile(r"[a-z0-9]{1,16}")


def make_ws_token(kid: str, secret: str, *, now: float | None = None, ttl: int = 300) -> str:
    """認識の HMAC トークン（v1.<kid>.<exp>.<sig>）を作る。

    秘密・トークンは戻り値以外に出さない。kid が不正、secret が空なら ValueError。
    """
    if not TOKEN_KID_PATTERN.fullmatch(kid or ""):
        raise ValueError("kid must match [a-z0-9]{1,16}")
    if not secret:
        raise ValueError("secret is empty")
    exp = int(now if now is not None else time.time()) + ttl
    signed = f"v1.{kid}.{exp}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"v1.{kid}.{exp}.{signature}"


def check_ws(
    ws_url: str,
    *,
    token: str = "",
    api_key: str = "",
    timeout: float = DEFAULT_TIMEOUT,
) -> CheckResult:
    """WSS のハンドシェイクだけを試す（フレームは送らない。トークン/鍵はログに出さない）。"""
    parts = urlsplit(ws_url)
    unsafe = _reject_unsafe_url(parts, "クラウド認識（WSS）")
    if unsafe is not None:
        return unsafe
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
    if token:
        headers.append(f"Authorization: Bearer {token}")
    elif api_key:
        # 旧方式。認識側の移行が終わったら使わない（非推奨）。
        headers.append(f"X-API-Key: {api_key}")
    request = ("\r\n".join(headers) + "\r\n\r\n").encode()
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        if parts.scheme == "wss":
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
        with sock:
            sock.sendall(request)
            chunks = bytearray()
            while b"\r\n\r\n" not in chunks and len(chunks) < 8192:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                chunks.extend(chunk)
            response = chunks.decode("utf-8", "replace")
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
        return CheckResult("クラウド認識（WSS）", NG, "HTTP 401（トークン/鍵の不一致）")
    fields = first.split()
    code = fields[1] if len(fields) > 1 and fields[1].isdigit() else ""
    if not code:
        return CheckResult(
            "クラウド認識（WSS）", NG, "応答が不正（ハンドシェイク失敗）"
        )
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


def _first_env(*names: str) -> str:
    """最初に見つかった環境変数の値（設計 §7 の名前と VENUE_* の両方を受ける）。"""
    for name in names:
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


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
        default=_first_env("VENUE_IR_API_KEY", "IR_CONTROLLER_API_KEY"),
        help="赤外線の X-API-Key（環境変数推奨。ログには出しません）",
    )
    parser.add_argument(
        "--ws-url",
        default=os.environ.get("VENUE_WS_URL", ""),
        help="クラウド認識の WebSocket URL（wss://.../ws/frames）。未指定なら未確認",
    )
    parser.add_argument(
        "--camera-api-key",
        default=_first_env("VENUE_CAMERA_API_KEY", "CAMERA_API_KEY"),
        help="カメラの X-API-Key（環境変数推奨。ログには出しません）",
    )
    parser.add_argument(
        "--ws-token",
        default=_first_env("VENUE_WS_TOKEN"),
        help="WSS の Bearer トークン（v1.<kid>.<exp>.<sig>。環境変数 VENUE_WS_TOKEN）",
    )
    parser.add_argument(
        "--ws-kid",
        default=_first_env("VENUE_WS_KID"),
        help="HMAC トークンを生成する kid（VENUE_WS_SECRET と組で指定）",
    )
    parser.add_argument(
        "--ws-secret",
        default=_first_env("VENUE_WS_SECRET"),
        help="HMAC トークンを生成する秘密（ログには出しません）",
    )
    parser.add_argument(
        "--ws-api-key",
        default=_first_env("VENUE_WS_API_KEY", "CLOUD_API_KEY"),
        help="旧 WSS の X-API-Key（非推奨。トークンが優先）",
    )
    parser.add_argument(
        "--lan-prefix",
        action="append",
        default=None,
        help="LAN 側とみなす住所の接頭辞（複数可。既定: 192.168.10., 192.168.137.）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    ws_kid = (args.ws_kid or "").strip()
    ws_secret = (args.ws_secret or "").strip()
    ws_token = (args.ws_token or "").strip()
    if not ws_token:
        if bool(ws_kid) != bool(ws_secret):
            print("NG: --ws-kid と --ws-secret は両方指定してください", file=sys.stderr)
            return 1
        if ws_kid:
            try:
                ws_token = make_ws_token(ws_kid, ws_secret)
            except ValueError as exc:
                print(f"NG: トークンを生成できません: {exc}", file=sys.stderr)
                return 1
    if args.ws_url and not ws_token and args.ws_api_key:
        print(
            "注意: 旧 X-API-Key（--ws-api-key / CLOUD_API_KEY）は非推奨です。"
            "--ws-token か --ws-kid/--ws-secret を使ってください。",
            file=sys.stderr,
        )

    if not args.camera_url:
        print("NG: --camera-url（または VENUE_CAMERA_URL）が必要です", file=sys.stderr)
        return 1

    camera = check_camera(
        args.camera_url, api_key=args.camera_api_key, timeout=args.timeout
    )
    internet = check_internet(args.internet_url, args.timeout)
    interfaces = collect_interfaces()
    lan_prefixes = tuple(args.lan_prefix or DEFAULT_LAN_PREFIXES)
    local_ip = internet_local_ip()
    gateway = evaluate_routes(
        interfaces,
        local_ip,
        internet.status == OK,
        lan_prefixes,
    )
    collisions = evaluate_address_collisions(interfaces, local_ip, lan_prefixes)
    if args.ws_url:
        ws = check_ws(
            args.ws_url,
            token=ws_token,
            api_key=args.ws_api_key,
            timeout=args.timeout,
        )
    else:
        ws = CheckResult("クラウド認識（WSS）", UNKNOWN, "URL 未指定（--ws-url）")

    if args.ir_url:
        ir = check_ir(args.ir_url, api_key=args.ir_api_key, timeout=args.timeout)
    else:
        ir = CheckResult("赤外線 /api/health", UNKNOWN, "URL 未指定（--ir-url）")

    results = [camera, internet, gateway, collisions, ir, ws]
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
