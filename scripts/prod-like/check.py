#!/usr/bin/env python3
"""本番相当の compose（認証あり）が正しく配線されているかを確認する。

scripts/prod-like/run.sh から呼ばれる。実クラウドや実秘密は使わない。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

ADMIN_PASSWORD = "prod-like-admin-password"
INTERNAL_API_KEY = "prod-like-internal-key"
BACKEND_PUBLIC_URL = "http://backend:8080"

failures: list[str] = []


def request(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    *,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    data = None
    all_headers = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        all_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=all_headers)
    try:
        with opener.open(req, timeout=10) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            # 本文を読む途中で切れても、ステータスだけで確認を判定する。
            body = ""
        return exc.code, body
    except Exception as exc:  # 接続断・リセット・タイムアウトなども確認名付きで失敗させる。
        return 0, f"connection error: {type(exc).__name__}: {exc}"


def json_object(body: str) -> dict:
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"OK: {name}")
        return
    message = f"NG: {name}" + (f" ({detail})" if detail else "")
    print(message, file=sys.stderr)
    failures.append(message)


def wait_for(opener: urllib.request.OpenerDirector, url: str, seconds: int = 120) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            status, _ = request(opener, "GET", url)
            if status == 200:
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(2)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--front", required=True)
    parser.add_argument("--backend", required=True)
    args = parser.parse_args()
    front = args.front.rstrip("/")
    backend = args.backend.rstrip("/")

    anonymous = urllib.request.build_opener()
    session_jar = http.cookiejar.CookieJar()
    session = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(session_jar)
    )

    check("front が起動する（/api/healthz）", wait_for(anonymous, f"{front}/api/healthz"))
    check("backend が起動する（/api/healthz）", wait_for(anonymous, f"{backend}/api/healthz"))

    status, _ = request(anonymous, "GET", f"{front}/api/healthz")
    check("front 経由の /api/healthz が 200（DB 疎通）", status == 200, f"status={status}")
    status, _ = request(anonymous, "GET", f"{backend}/api/healthz")
    check("backend 直の /api/healthz が 200（DB 疎通）", status == 200, f"status={status}")

    status, _ = request(anonymous, "GET", f"{backend}/api/cameras")
    check("未ログインの backend 管理 API が 401", status == 401, f"status={status}")
    status, _ = request(anonymous, "GET", f"{front}/api/cameras")
    check("未ログインの front 経由 API が 401", status == 401, f"status={status}")

    status, _ = request(
        session,
        "POST",
        f"{front}/api/auth/login",
        body={"password": "wrong-password"},
    )
    check("誤ったパスワードのログインが 401", status == 401, f"status={status}")

    status, body = request(
        session,
        "POST",
        f"{front}/api/auth/login",
        body={"password": ADMIN_PASSWORD},
    )
    check("正しいパスワードでログインできる", status == 200, f"status={status} body={body[:120]}")
    status, me = request(session, "GET", f"{front}/api/auth/me")
    check(
        "ログイン状態が authenticated:true",
        status == 200 and json_object(me).get("authenticated") is True,
        f"status={status} body={me[:120]}",
    )

    status, body = request(session, "GET", f"{front}/api/cameras")
    check("ログイン後の front 経由 API が 200", status == 200, f"status={status}")
    check(
        "ログイン後の API 応答に cameras がある",
        status == 200 and isinstance(json_object(body).get("cameras"), list),
    )

    status, body = request(anonymous, "GET", f"{front}/config.json")
    api_base = json_object(body).get("apiBaseUrl", "")
    check(
        "front が backend の実行時設定を知っている（/config.json、BACKEND_PUBLIC_URL）",
        status == 200 and api_base == BACKEND_PUBLIC_URL,
        f"status={status} apiBaseUrl={api_base!r}",
    )

    event_id = f"prod-like-{uuid.uuid4()}"
    detection = {
        "event_id": event_id,
        "camera_id": "demo-camera-1",
        "motion_code": "POSE_RIGHT_HAND_UP",
        "confidence": 0.9,
        "detected_at": "2026-12-03T00:00:00Z",
    }
    status, _ = request(anonymous, "POST", f"{backend}/internal/detections", body=detection)
    check("鍵なしの検出イベントが 401", status == 401, f"status={status}")

    status, body = request(
        anonymous,
        "POST",
        f"{backend}/internal/detections",
        body=detection,
        headers={"X-API-Key": INTERNAL_API_KEY},
    )
    check("鍵ありの検出イベントが受理される", status == 200, f"status={status} body={body[:120]}")

    status, body = request(session, "GET", f"{front}/api/logs?limit=100")
    recorded = status == 200 and event_id in body
    check("鍵ありの検出イベントがログに記録される", recorded, f"status={status}")

    status, _ = request(session, "POST", f"{front}/api/auth/logout")
    check("ログアウトできる", status == 200, f"status={status}")
    status, _ = request(session, "GET", f"{front}/api/cameras")
    check("ログアウト後の API が 401", status == 401, f"status={status}")

    if failures:
        print(f"\n{len(failures)} 件失敗しました", file=sys.stderr)
        return 1
    print("\nすべて成功しました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
