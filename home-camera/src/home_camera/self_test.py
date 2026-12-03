"""Upload/latency self-test and a venue recommendation."""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit

from .config import ConfigurationError, Settings
from .uploader import CloudError, WebSocketSender


@dataclass(frozen=True)
class Recommendation:
    fps: float
    width: int
    height: int
    quality: int
    note: str = ""


@dataclass(frozen=True)
class Measurement:
    elapsed_seconds: float
    bytes_sent: int
    upload_mbps: float
    rtt_median_ms: float | None
    rtt_samples: int
    # Bytes acknowledged by the last successful pong. Bytes sent after that
    # are not known to have arrived, so they are not counted as throughput.
    confirmed_bytes: int = 0
    # A ping that timed out means the path stopped responding mid-test.
    ping_timeouts: int = 0


def recommend(mbps: float) -> Recommendation:
    """Map measured upload throughput to a starting profile.

    The thresholds leave about 25% headroom over 30 KB frames at the
    recommended rate. Recognition currently expects 15 fps windows, so a lower
    recommendation is a signal to consider the local recognition on PC-B.
    """
    if mbps >= 4.8:
        return Recommendation(15, 640, 480, 70)
    if mbps >= 2.4:
        return Recommendation(10, 640, 480, 60, "15fps の認識窓には不足。PC-B のローカル認識も検討する")
    if mbps >= 1.2:
        return Recommendation(8, 480, 360, 60, "クラウド認識は精度が落ちる可能性。PC-B のローカル認識を推奨")
    if mbps >= 0.6:
        return Recommendation(5, 320, 240, 50, "クラウド認識は非推奨。PC-B のローカル認識へ切り替える")
    return Recommendation(2, 320, 240, 40, "回線が細い。クラウド認識は使わず PC-B のローカル認識にする")


def make_test_payload(size: int) -> bytes:
    """Synthetic JPEG-sized payload with a valid 1x1 SOF0 header.

    Recognition rejects frames whose JPEG dimensions cannot be read (#211),
    so the payload carries a SOF0 segment with 1x1 dimensions. The remaining
    bytes are padding; recognition reads only the header and never decodes
    the self-test frames.
    """
    if size < 1024:
        raise ValueError("payload size must be at least 1024 bytes")
    # SOI, SOF0 (length 7: precision + height + width), 1x1, EOI.
    header = b"\xff\xd8\xff\xc0\x00\x07\x08\x00\x01\x00\x01"
    footer = b"\xff\xd9"
    return header + b"\x00" * (size - len(header) - len(footer)) + footer


def measure(
    url: str,
    api_key: str = "",
    *,
    token_kid: str | None = None,
    token_secret: str | None = None,
    duration_seconds: float,
    payload_size: int = 30_000,
    ping_interval_seconds: float = 1.0,
    sender=None,
) -> Measurement:
    if duration_seconds <= 0:
        raise ValueError("duration must be positive")
    payload = make_test_payload(payload_size)
    sender = sender or WebSocketSender(
        url,
        api_key,
        token_kid=token_kid,
        token_secret=token_secret,
    )
    sender.connect()
    started = time.perf_counter()
    bytes_sent = 0
    confirmed_bytes = 0
    confirmed_elapsed = 0.0
    rtts: list[float] = []
    ping_timeouts = 0
    last_ping = started
    try:
        while True:
            now = time.perf_counter()
            if now - started >= duration_seconds:
                break
            sender.send(payload)
            bytes_sent += len(payload)
            now = time.perf_counter()
            if now - last_ping >= ping_interval_seconds:
                rtt = sender.ping()
                if rtt is None:
                    ping_timeouts += 1
                else:
                    rtts.append(rtt)
                    # The pong confirms everything sent before the ping.
                    confirmed_bytes = bytes_sent
                    confirmed_elapsed = time.perf_counter() - started
                last_ping = now
    finally:
        sender.close()
    elapsed = time.perf_counter() - started
    # Only bytes up to the last acknowledged pong are counted; a stalled tail
    # must not look like usable upload capacity.
    mbps = (confirmed_bytes * 8 / confirmed_elapsed / 1_000_000) if confirmed_elapsed > 0 else 0.0
    return Measurement(
        elapsed_seconds=elapsed,
        bytes_sent=bytes_sent,
        upload_mbps=mbps,
        rtt_median_ms=(statistics.median(rtts) * 1000) if rtts else None,
        rtt_samples=len(rtts),
        confirmed_bytes=confirmed_bytes,
        ping_timeouts=ping_timeouts,
    )


def _url_parts(url: str) -> SplitResult | None:
    """URL を分解する。ポートが数値でない等の ValueError は None。"""
    try:
        parts = urlsplit(url)
        parts.port  # 範囲・数値の検査（値は使わない）
    except ValueError:
        return None
    return parts


def _display_url(parts: SplitResult) -> str:
    """資格情報・クエリを除いた表示用 URL。"""
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}{parts.path or '/'}"


def run_self_test(duration_seconds: float, payload_size: int) -> int:
    """Run from the CLI.

    Requires CLOUD_WS_URL and either CLOUD_TOKEN_KID/CLOUD_TOKEN_SECRET
    (HMAC) or the legacy CLOUD_API_KEY.
    """
    try:
        settings = Settings.from_env(require_camera=False)
    except ConfigurationError as exc:
        print(f"NG: {exc}")
        return 2
    except ValueError:
        # urlparse が投げる ValueError には入力が含まれ得るため表示しない。
        print("NG: CLOUD_WS_URL の形式が正しくありません")
        return 2
    parts = _url_parts(settings.cloud_ws_url)
    if parts is None:
        print("NG: CLOUD_WS_URL の形式が正しくありません（ポート番号を確認）")
        return 2
    if parts.username or parts.password or parts.query:
        print("NG: CLOUD_WS_URL に資格情報やクエリを付けないでください")
        return 2
    print("注意: 認識サービスは同時1接続。home-camera を動かしている場合は止めてから実行する")
    print(
        f"計測: {_display_url(parts)} に "
        f"{payload_size} バイトを {duration_seconds:.0f} 秒送ります"
    )
    try:
        result = measure(
            settings.cloud_ws_url,
            settings.cloud_api_key,
            token_kid=settings.cloud_token_kid,
            token_secret=settings.cloud_token_secret,
            duration_seconds=duration_seconds,
            payload_size=payload_size,
        )
    except CloudError:
        # 例外本文には応答ヘッダー・本文が入り得るため表示しない。
        print("NG: 接続できません（認証または接続のエラー）。URL・鍵・回線を確認してください")
        return 1
    except OSError as exc:
        print(f"NG: 接続できません（{type(exc).__name__}）。URL・回線を確認してください")
        return 1

    rtt = f"{result.rtt_median_ms:.0f} ms（{result.rtt_samples} 回）" if result.rtt_median_ms is not None else "未測定"
    print(f"結果: 上り {result.upload_mbps:.2f} Mbps / RTT {rtt} / 送信 {result.bytes_sent} バイト")
    if result.rtt_samples == 0:
        print("NG: ping に応答が無く RTT を測定できませんでした。URL・回線・同時接続を確認してください")
        print("（RTT が分からないため、推奨プロファイルは出しません）")
        return 1
    if result.ping_timeouts > 0:
        print(f"NG: 計測中に ping 応答が {result.ping_timeouts} 回途切れました。回線が不安定です")
        print("（応答が途切れた後の到達は確認できないため、推奨プロファイルは出しません）")
        return 1
    rec = recommend(result.upload_mbps)
    print(
        "推奨: "
        f"TARGET_FPS={rec.fps:g} MAX_WIDTH={rec.width} MAX_HEIGHT={rec.height} JPEG_QUALITY={rec.quality}"
    )
    if rec.note:
        print(f"注意: {rec.note}")
    print("この値は目安。展示前日と当日に再実行し、回線が変わったら見直す。")
    return 0
