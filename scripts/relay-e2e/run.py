#!/usr/bin/env python3
"""家の中継役の通し試験（1コマンド）。

    python3 scripts/relay-e2e/run.py

compose で backend / mock-ir / 中継役 / 失敗用 IR / 結果再送用プロキシを起動し、
  1. キュー → 中継役 → mock-ir → 成功結果
  2. 同じコマンドを再度流しても二重送信しない
  3. mock-ir の代わりに 5xx を返すと結果が failed になる
  4. 結果返却が 500 のときは再試行して最終的に成功する
を確認して終了コードで合否を返す。最後に自分の compose を必ず down する。

実クラウド・実機は使わない。値はすべてローカル用のダミー。
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# 同じ名前の同時実行で先発の資源を消さないよう、実行ごとに必ず一意な名前にする。
# 固定名は受け付けない（RELAY_TEST_PROJECT は使わない）。
PROJECT = f"remo-trace-relaytest-{os.getpid()}-{secrets.token_hex(3)}"
BACKEND_PORT = os.environ.get("BACKEND_PORT", "28080")
MOCK_IR_PORT = os.environ.get("MOCK_IR_PORT", "28081")
PROXY_PORT = os.environ.get("PROXY_PORT", "28990")
FAILING_IR_PORT = os.environ.get("FAILING_IR_PORT", "28991")
MOCK_IR_KEY = "dev-mock-ir-key"
RELAY_TOKEN = "local-relay-token"

COMPOSE = [
    "docker",
    "compose",
    "-f",
    str(ROOT / "docker-compose.yml"),
    "-f",
    str(ROOT / "docker-compose.relay-test.yml"),
    "-p",
    PROJECT,
]
ENV = {
    **os.environ,
    "COMPOSE_PROJECT_NAME": PROJECT,
    "BACKEND_PORT": BACKEND_PORT,
    "MOCK_IR_PORT": MOCK_IR_PORT,
    "FRONT_PORT": os.environ.get("FRONT_PORT", "25173"),
    "PROXY_PORT": PROXY_PORT,
    "FAILING_IR_PORT": FAILING_IR_PORT,
}


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*COMPOSE, *args],
        cwd=ROOT,
        env=ENV,
        text=True,
        capture_output=True,
        check=False,
    )
    if check and result.returncode != 0:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(f"compose {' '.join(args)} failed ({result.returncode})")
    return result


def request(method: str, url: str, payload: dict | None = None, headers: dict | None = None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=body, method=method, headers=request_headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def api(method: str, path: str, payload: dict | None = None):
    return request(method, f"http://127.0.0.1:{BACKEND_PORT}{path}", payload)


def mock_sends() -> list:
    status, body = request(
        "GET",
        f"http://127.0.0.1:{MOCK_IR_PORT}/api/mock/sends",
        headers={"X-API-Key": MOCK_IR_KEY},
    )
    if status != 200:
        raise SystemExit(f"mock-ir sends: HTTP {status} {body}")
    return body.get("sends") or []


def db(query: str) -> str:
    result = compose(
        "exec", "-T", "db", "psql", "-U", "remo_trace", "-d", "remo_trace", "-tAc", query
    )
    return result.stdout.strip()


def command_row(command_id: str) -> tuple[str, str, int]:
    row = db(
        "select status || '|' || error || '|' || attempts from ir_commands "
        f"where id = '{command_id}'"
    )
    status, error, attempts = row.split("|", 2)
    return status, error, int(attempts)


def ensure_project_empty() -> None:
    """既存のコンテナ・ボリューム・ネットワークがあるプロジェクトでは実行しない。"""
    filters = (
        ("containers", ["docker", "ps", "-a", "-q"]),
        ("volumes", ["docker", "volume", "ls", "-q"]),
        ("networks", ["docker", "network", "ls", "-q"]),
    )
    for label, command in filters:
        result = subprocess.run(
            [*command, "--filter", f"label=com.docker.compose.project={PROJECT}"],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise SystemExit(f"could not inspect docker {label}; aborting")
        if result.stdout.strip():
            raise SystemExit(
                f"compose project {PROJECT} already has {label}; aborting"
            )


def wait_http(
    url: str,
    *,
    headers: dict | None = None,
    expected_status: int = 200,
    timeout_seconds: int = 60,
) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            status, _ = request("GET", url, headers=headers)
            if status == expected_status:
                return
        except Exception:  # noqa: BLE001 - 起動待ち
            pass
        time.sleep(1)
    raise SystemExit(f"{url} did not return {expected_status} in {timeout_seconds}s")


def wait_backend(timeout_seconds: int = 90) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            status, _ = api("GET", "/healthz")
            if status == 200:
                return
        except Exception:  # noqa: BLE001 - 起動待ち
            pass
        time.sleep(1)
    raise SystemExit("backend did not become healthy")


def enqueue_command(action_id: str) -> str:
    status, body = api("POST", f"/api/actions/{action_id}/execute")
    if status != 200:
        raise SystemExit(f"execute: HTTP {status} {body}")
    message = str(body.get("message") or "")
    if "中継" not in message and "queued" not in message.lower():
        raise SystemExit(f"execute did not queue for the relay: {body}")
    command_id = db("select id from ir_commands order by created_at desc limit 1")
    if not command_id:
        raise SystemExit("no ir_commands row was created")
    return command_id


def run_relay(service: str) -> None:
    result = compose("run", "--rm", "-T", service, check=False)
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(f"{service} failed ({result.returncode})")


def main() -> None:
    ensure_project_empty()
    failed: BaseException | None = None
    try:
        print(f"[1/6] compose を起動 (project={PROJECT})")
        compose(
            "up",
            "-d",
            "--build",
            "db",
            "backend",
            "mock-ir",
            "ir-down",
            "failing-ir",
            "flaky-proxy",
        )
        wait_backend()
        wait_http(
            f"http://127.0.0.1:{MOCK_IR_PORT}/api/health",
            headers={"X-API-Key": MOCK_IR_KEY},
        )
        wait_http(f"http://127.0.0.1:{FAILING_IR_PORT}/")
        wait_http(f"http://127.0.0.1:{PROXY_PORT}/__state")

        print("[2/6] 赤外線の家電とアクションを作る")
        status, appliance = api(
            "POST",
            "/api/appliances",
            {
                "name": "通し試験照明",
                "category": "照明",
                "controlProvider": "ESP32_IR",
                "controllerId": "main-ir",
            },
        )
        if status != 201:
            raise SystemExit(f"create appliance: HTTP {status} {appliance}")
        status, action = api(
            "POST",
            "/api/actions",
            {
                "applianceId": appliance["id"],
                "name": "通し試験 オン",
                "providerType": "ESP32_IR",
                "params": {
                    "controllerId": "main-ir",
                    "repeat": 1,
                    "signal": {
                        "protocol": "NEC",
                        "bits": 32,
                        "code": "0x00FF18E7",
                        "carrierHz": 38000,
                    },
                },
            },
        )
        if status != 201:
            raise SystemExit(f"create action: HTTP {status} {action}")

        print("[3/6] キュー → 中継役 → mock-ir → 成功")
        success_command = enqueue_command(action["id"])
        before = len(mock_sends())
        run_relay("relay-success")
        sends = mock_sends()
        if len(sends) != before + 1:
            raise SystemExit(f"mock-ir sends = {len(sends)}, want {before + 1}")
        status, error, attempts = command_row(success_command)
        if (status, error, attempts) != ("DONE", "", 1):
            raise SystemExit(
                f"success command = {status=} {error=} {attempts=}, want DONE/''/1"
            )

        print("[4/6] 同じコマンドをもう一度流しても二重送信しない")
        run_relay("relay-success")
        if len(mock_sends()) != len(sends):
            raise SystemExit("relay sent the already-completed command again")
        if command_row(success_command) != ("DONE", "", 1):
            raise SystemExit("completed command changed after a second relay run")

        print("[5/6] IR が 5xx のときは failed として記録される")
        failure_command = enqueue_command(action["id"])
        before = len(mock_sends())
        run_relay("relay-failure")
        if len(mock_sends()) != before:
            raise SystemExit("relay sent to mock-ir during the failure case")
        status, error, attempts = command_row(failure_command)
        if status != "DONE" or "simulated infrared failure" not in error:
            raise SystemExit(f"failure command = {status=} {error=} {attempts=}")
        if attempts != 1:
            raise SystemExit(f"failure command attempts = {attempts}, want 1")

        print("[6/6] 結果返却が 500 のときは再試行する")
        retry_command = enqueue_command(action["id"])
        before = len(mock_sends())
        compose("up", "-d", "relay-retry")
        try:
            deadline = time.time() + 60
            while time.time() < deadline:
                status, error, attempts = command_row(retry_command)
                if status == "DONE":
                    break
                time.sleep(1)
            else:
                raise SystemExit("result retry did not complete within 60 seconds")
        finally:
            compose("stop", "relay-retry", check=False)
        if (status, error, attempts) != ("DONE", "", 1):
            raise SystemExit(f"retry command = {status=} {error=} {attempts=}")
        if len(mock_sends()) != before + 1:
            raise SystemExit("retry case did not send exactly once to mock-ir")
        _, proxy_state = request("GET", f"http://127.0.0.1:{PROXY_PORT}/__state")
        if not proxy_state or proxy_state.get("failed_results", 0) < 1:
            raise SystemExit(f"result failure was not injected: {proxy_state}")

        print("PASS: relay e2e (success / no double send / failed / retry)")
    except BaseException as exc:  # noqa: BLE001 - finally で片付けてから再送出する
        failed = exc
        raise
    finally:
        cleanup = compose("down", "-v", check=False)
        if cleanup.returncode != 0:
            print(cleanup.stdout)
            print(cleanup.stderr, file=sys.stderr)
            print(f"cleanup failed for {PROJECT}", file=sys.stderr)
            if failed is None:
                raise SystemExit(f"cleanup failed for {PROJECT}")


if __name__ == "__main__":
    main()
