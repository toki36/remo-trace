#!/usr/bin/env python3
"""認識のクラウド化の通し試験（1コマンド）。

    python3 scripts/recognition-e2e/run.py

模擬 MJPEG カメラ → home-camera → 認識（WS 入力・engine・送信）→ backend を
起動し、検出イベントが backend の操作ログに残ることを確認する。認証（中継→
認識の X-API-Key、認識→backend の X-API-Key）は有効にしたまま確認する。
home-camera を再起動して再接続も 1 回試す。終了コードで合否を返し、最後に
自分の compose（project）だけを down する。

実カメラ・実クラウドは使わない。映像は保存しない（模擬カメラは固定 JPEG を
メモリ上で流すだけ）。MediaPipe の人体検出は生成映像では動かないため、認識の
detect() だけを固定ポーズに差し替える（scripts/recognition-e2e/recognition_entry.py）。
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = f"remo-trace-recognitiontest-{os.getpid()}-{secrets.token_hex(3)}"
BACKEND_PORT = os.environ.get("BACKEND_PORT", "38180")
RECOGNITION_PORT = os.environ.get("RECOGNITION_PORT", "38190")
CAMERA_ID = "e2e-cloud-camera"
MOTION_CODE = "POSE_RIGHT_HAND_UP"
INGEST_KEY = "e2e-ingest-key"
INTERNAL_KEY = "e2e-internal-key"

COMPOSE = [
    "docker",
    "compose",
    "-f",
    str(ROOT / "docker-compose.recognition-test.yml"),
    "-p",
    PROJECT,
]
ENV = {
    **os.environ,
    "COMPOSE_PROJECT_NAME": PROJECT,
    "BACKEND_PORT": BACKEND_PORT,
    "RECOGNITION_PORT": RECOGNITION_PORT,
}

failures: list[str] = []


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*COMPOSE, *args], cwd=ROOT, env=ENV, text=True, capture_output=True
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker compose {' '.join(args)} failed: {result.stderr.strip()}"
        )
    return result


def request(url: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except OSError as exc:
        return 0, str(exc)


def wait_for(predicate, seconds: int, name: str) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:  # noqa: BLE001 - 起動待ちは再試行する
            pass
        time.sleep(2)
    print(f"NG: {name}（{seconds} 秒待っても条件を満たしません）", file=sys.stderr)
    failures.append(name)
    return False


def fetch_logs() -> list[dict]:
    status, body = request(f"http://127.0.0.1:{BACKEND_PORT}/api/logs?limit=100")
    if status != 200:
        return []
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return []
    logs = payload.get("logs")
    return logs if isinstance(logs, list) else []


def matching_logs() -> list[dict]:
    return [
        log
        for log in fetch_logs()
        if log.get("cameraId") == CAMERA_ID or log.get("camera_id") == CAMERA_ID
    ]


def check_auth_rejects_key(api_key: str, label: str) -> bool:
    key = secrets.token_urlsafe(16)
    request_bytes = (
        "GET /ws/frames HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{RECOGNITION_PORT}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"X-API-Key: {api_key}\r\n"
        "\r\n"
    ).encode()
    try:
        with socket.create_connection(("127.0.0.1", int(RECOGNITION_PORT)), timeout=5) as sock:
            sock.sendall(request_bytes)
            response = sock.recv(512).decode("utf-8", "replace")
    except OSError as exc:
        print(f"NG: 認識の認証確認に接続できません: {exc}", file=sys.stderr)
        failures.append(f"認証（{label}）")
        return False
    if not response.startswith("HTTP/1.1 401"):
        print(f"NG: {label} で 401 になりません: {response.splitlines()[:1]}", file=sys.stderr)
        failures.append(f"認証（{label}）")
        return False
    print(f"OK: {label} は 401")
    return True


def main() -> int:
    started = True  # up が途中で失敗しても、残った資源のログと後片付けを試みる。
    code = 1
    try:
        print(f"起動: project={PROJECT} backend={BACKEND_PORT} recognition={RECOGNITION_PORT}")
        compose("up", "-d", "--build")

        if not wait_for(
            lambda: request(f"http://127.0.0.1:{BACKEND_PORT}/healthz")[0] == 200,
            120,
            "backend の起動",
        ):
            return 1

        if not wait_for(
            lambda: bool(matching_logs()), 120, "検出イベントが操作ログに出る"
        ):
            return 1
        print(f"OK: 認識 → backend のログ（camera_id={CAMERA_ID}）")

        check_auth_rejects_key("wrong-key", "誤った X-API-Key")
        check_auth_rejects_key(INGEST_KEY, "切替後の正しい旧 X-API-Key")

        before = len(matching_logs())
        # 認識の時系列状態（保持中のジェスチャー）がリセットされるよう、
        # 再接続までに gap（1.5 秒）を空ける。
        compose("stop", "home-camera")
        time.sleep(3)
        compose("start", "home-camera")
        if not wait_for(
            lambda: len(matching_logs()) > before,
            120,
            "再接続後の検出イベント",
        ):
            return 1
        print("OK: home-camera の再接続後も検出が届く")

        if failures:
            print(f"\n{len(failures)} 件失敗しました", file=sys.stderr)
            return 1
        print("\nすべて成功しました")
        code = 0
        return 0
    except Exception as exc:  # noqa: BLE001 - 失敗理由をそのまま返す
        print(f"NG: {exc}", file=sys.stderr)
        return 1
    finally:
        if started and code != 0:
            logs = compose("logs", "--no-color", "--tail", "100", check=False)
            print("\n--- 失敗時のログ ---", file=sys.stderr)
            print(logs.stdout or logs.stderr, file=sys.stderr)
        if started:
            down = compose("down", "-v", "--remove-orphans", check=False)
            if down.returncode != 0:
                print(
                    f"NG: 後片付け（down -v）に失敗しました: {down.stderr.strip()}",
                    file=sys.stderr,
                )
                if code == 0:
                    # finally から戻り値は変えられないため、ここで終了コードを返す。
                    raise SystemExit(1)


if __name__ == "__main__":
    sys.exit(main())
