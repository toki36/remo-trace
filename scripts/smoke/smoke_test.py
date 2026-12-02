#!/usr/bin/env python3
"""配備後の主要経路を1コマンドで確認するスモークテスト。

front / backend の /healthz、ログイン、未ログイン時の 401、検出イベントの
送信と操作ログへの記録を確認し、--stop-start を付けた場合だけ Cloud SQL の
停止→起動後の復帰も確認する。結果は OK / NG / 未確認 の表で表示し、NG が
1つでもあれば終了コード 1 を返す。

値（パスワード・鍵・ID トークン）は引数か環境変数で受け取り、保存しない。
ローカルの compose でも、Cloud Run の proxy 経由でも実行できる。

使い方:
    python3 scripts/smoke/smoke_test.py \
        --front-url http://127.0.0.1:5173 \
        --backend-url http://127.0.0.1:8080

    # 認証ありの環境（値は環境変数から。コマンド履歴に残さない）
    SMOKE_ADMIN_PASSWORD=... SMOKE_INTERNAL_API_KEY=... \
        python3 scripts/smoke/smoke_test.py \
        --front-url http://127.0.0.1:8081 --backend-url http://127.0.0.1:8082
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

OK = "OK"
NG = "NG"
UNKNOWN = "未確認"

DEFAULT_TIMEOUT = 15.0
DEFAULT_WAIT = 60
DETECTION_MOTION_CODE = "POSE_RIGHT_HAND_UP"


@dataclass
class Check:
    name: str
    result: str
    detail: str


def request(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    *,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read()
        status = error.code
    except OSError as error:
        return 0, {}, str(error)
    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text) if text else {}
    except json.JSONDecodeError:
        payload = {"body": text[:200]}
    return status, payload, text


def new_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )


def wait_for_healthz(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    headers: dict[str, str],
    seconds: int,
) -> tuple[bool, str]:
    deadline = time.time() + seconds
    last = "no attempt"
    while time.time() < deadline:
        status, _, text = request(opener, "GET", f"{url}/healthz", headers=headers, timeout=5)
        if status == 200:
            return True, "200"
        last = f"HTTP {status}" if status else text
        time.sleep(1)
    return False, last


def check_healthz(
    opener: urllib.request.OpenerDirector,
    name: str,
    base_url: str,
    headers: dict[str, str],
    wait: int,
) -> Check:
    ok, detail = wait_for_healthz(opener, base_url, headers=headers, seconds=wait)
    return Check(name, OK if ok else NG, detail)


def run(args: argparse.Namespace) -> int:
    token = args.id_token or os.environ.get("SMOKE_ID_TOKEN", "")
    base_headers = {"Authorization": f"Bearer {token}"} if token else {}
    internal_key = args.internal_api_key or os.environ.get("SMOKE_INTERNAL_API_KEY", "")
    admin_password = args.admin_password or os.environ.get("SMOKE_ADMIN_PASSWORD", "")
    front = args.front_url.rstrip("/")
    backend = args.backend_url.rstrip("/")
    checks: list[Check] = []

    opener = new_opener()

    # 1. front / backend の healthz
    checks.append(check_healthz(opener, "front /healthz", front, base_headers, args.wait))
    checks.append(check_healthz(opener, "backend /healthz", backend, base_headers, args.wait))

    # 2. 認証の状態を確認
    status, me, _ = request(opener, "GET", f"{backend}/api/auth/me", headers=base_headers)
    if status != 200:
        checks.append(Check("ログイン", UNKNOWN, f"auth/me が HTTP {status}"))
        auth_enabled = None
    else:
        auth_enabled = bool(me.get("authEnabled"))
        if not auth_enabled:
            checks.append(Check("ログイン", UNKNOWN, "サーバーの認証が無効（ローカル既定）"))
        elif not admin_password:
            checks.append(Check("ログイン", UNKNOWN, "SMOKE_ADMIN_PASSWORD 未指定"))
        else:
            status, login, _ = request(
                opener,
                "POST",
                f"{backend}/api/auth/login",
                body={"password": admin_password},
                headers=base_headers,
            )
            logged_in = status == 200 and bool(login.get("authenticated"))
            checks.append(
                Check("ログイン", OK if logged_in else NG, f"HTTP {status}")
            )

    # 3. 未ログインで管理 API が 401 になるか（認証が有効な場合だけ意味がある）
    if auth_enabled is None:
        checks.append(Check("未ログインの管理 API 401", UNKNOWN, "auth/me を確認できません"))
    elif not auth_enabled:
        checks.append(Check("未ログインの管理 API 401", UNKNOWN, "サーバーの認証が無効"))
    else:
        anonymous = new_opener()
        status, _, _ = request(
            anonymous, "GET", f"{backend}/api/cameras", headers=base_headers
        )
        checks.append(
            Check(
                "未ログインの管理 API 401",
                OK if status == 401 else NG,
                f"HTTP {status}",
            )
        )

    # 4. 検出イベントを送り、操作ログに残ることを確認
    event_id = f"smoke-{int(time.time() * 1000)}"
    detected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    detection_headers = {
        **base_headers,
        **({"X-API-Key": internal_key} if internal_key else {}),
    }
    status, detection, _ = request(
        opener,
        "POST",
        f"{backend}/internal/detections",
        body={
            "event_id": event_id,
            "camera_id": "demo-camera-1",
            "motion_code": DETECTION_MOTION_CODE,
            "confidence": 0.9,
            "detected_at": detected_at,
        },
        headers=detection_headers,
    )
    detection_status = detection.get("status", "")
    accepted = status == 200 and detection_status in {
        "executed",
        "failed",
        "rejected",
        "cooling_down",
    }
    checks.append(
        Check(
            "検出イベントの送信",
            OK if accepted else NG,
            f"HTTP {status} status={detection_status or '-'}"
            + (
                "（INTERNAL_API_KEY が必要な可能性）"
                if status == 401
                else ""
            ),
        )
    )

    if not accepted:
        checks.append(Check("操作ログへの記録", UNKNOWN, "検出イベントが受け付けられていません"))
    elif auth_enabled and not admin_password:
        checks.append(Check("操作ログへの記録", UNKNOWN, "ログインできないため確認できません"))
    else:
        status, logs, _ = request(
            opener, "GET", f"{backend}/api/logs?limit=200", headers=base_headers
        )
        found = any(
            item.get("eventId") == event_id for item in logs.get("logs", [])
        ) if status == 200 else False
        checks.append(
            Check(
                "操作ログへの記録",
                OK if found else NG,
                f"HTTP {status} event_id={event_id}",
            )
        )

    # 5. 停止→起動後の復帰（任意。--stop-start を付けたときだけ実行する）
    if not args.stop_start:
        checks.append(
            Check("停止→起動後の復帰", UNKNOWN, "--stop-start 未指定（任意）")
        )
    elif not (args.project and args.region and args.sql_instance):
        checks.append(
            Check("停止→起動後の復帰", UNKNOWN, "--project/--region/--sql-instance が必要")
        )
    else:
        checks.append(check_stop_start(args, base_headers))

    print_table(checks)
    failed = sum(1 for check in checks if check.result == NG)
    print()
    if failed:
        print(f"NG が {failed} 件あります。上の表の詳細を確認してください")
        return 1
    print("NG はありません（未確認の項目は状況に応じて手動で確認してください）")
    return 0


def check_stop_start(args: argparse.Namespace, headers: dict[str, str]) -> Check:
    """Cloud SQL を停止して再起動し、backend の healthz が戻るか確認する。

    実際の課金と停止を伴うため、軍曹が --stop-start を明示した場合だけ実行する。
    私たち（担当）は検証で実行しない。"""
    try:
        run_gcloud(
            [
                "gcloud",
                "sql",
                "instances",
                "patch",
                args.sql_instance,
                "--project",
                args.project,
                "--activation-policy=NEVER",
                "--quiet",
            ]
        )
        if not wait_sql(args, "STOPPED", args.stop_start_timeout):
            return Check("停止→起動後の復帰", NG, "Cloud SQL が停止しません")
        run_gcloud(
            [
                "gcloud",
                "sql",
                "instances",
                "patch",
                args.sql_instance,
                "--project",
                args.project,
                "--activation-policy=ALWAYS",
                "--quiet",
            ]
        )
        if not wait_sql(args, "RUNNABLE", args.stop_start_timeout):
            return Check("停止→起動後の復帰", NG, "Cloud SQL が起動しません")
        deadline = time.time() + args.wait
        opener = new_opener()
        while time.time() < deadline:
            status, _, _ = request(
                opener, "GET", f"{args.backend_url.rstrip('/')}/healthz", headers=headers
            )
            if status == 200:
                return Check("停止→起動後の復帰", OK, "停止→起動後に healthz 200")
            time.sleep(2)
        return Check("停止→起動後の復帰", NG, "起動後に healthz が戻りません")
    except (OSError, subprocess.CalledProcessError) as error:
        return Check("停止→起動後の復帰", NG, f"gcloud 実行に失敗: {error}")


def run_gcloud(command: list[str]) -> None:
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=600)


def wait_sql(args: argparse.Namespace, state: str, seconds: int) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        result = subprocess.run(
            [
                "gcloud",
                "sql",
                "instances",
                "describe",
                args.sql_instance,
                "--project",
                args.project,
                "--format=value(state)",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.stdout.strip() == state:
            return True
        time.sleep(5)
    return False


def print_table(checks: list[Check]) -> None:
    name_width = max(len("項目"), *(len(check.name) for check in checks))
    result_width = len("結果")
    print(f"{'項目'.ljust(name_width)}  {'結果'.ljust(result_width)}  詳細")
    print(f"{'-' * name_width}  {'-' * result_width}  {'-' * 40}")
    for check in checks:
        print(
            f"{check.name.ljust(name_width)}  {check.result.ljust(result_width)}  {check.detail}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="配備後の主要経路を確認するスモークテスト",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--front-url",
        default=os.environ.get("SMOKE_FRONT_URL", "http://127.0.0.1:5173"),
        help="front の URL（既定: SMOKE_FRONT_URL / http://127.0.0.1:5173）",
    )
    parser.add_argument(
        "--backend-url",
        default=os.environ.get("SMOKE_BACKEND_URL", "http://127.0.0.1:8080"),
        help="backend の URL（既定: SMOKE_BACKEND_URL / http://127.0.0.1:8080）",
    )
    parser.add_argument("--admin-password", default=os.environ.get("SMOKE_ADMIN_PASSWORD", ""))
    parser.add_argument("--internal-api-key", default=os.environ.get("SMOKE_INTERNAL_API_KEY", ""))
    parser.add_argument("--id-token", default=os.environ.get("SMOKE_ID_TOKEN", ""))
    parser.add_argument("--wait", type=int, default=DEFAULT_WAIT, help="healthz の待ち時間（秒）")
    parser.add_argument(
        "--stop-start",
        action="store_true",
        help="Cloud SQL の停止→起動後の復帰も確認する（課金と停止を伴う。軍曹が明示した場合だけ）",
    )
    parser.add_argument("--project", default=os.environ.get("SMOKE_GCP_PROJECT", ""))
    parser.add_argument("--region", default=os.environ.get("SMOKE_GCP_REGION", ""))
    parser.add_argument("--sql-instance", default=os.environ.get("SMOKE_SQL_INSTANCE", ""))
    parser.add_argument(
        "--stop-start-timeout",
        type=int,
        default=600,
        help="停止・起動それぞれの待ち時間（秒）",
    )
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
