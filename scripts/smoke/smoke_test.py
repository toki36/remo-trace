#!/usr/bin/env python3
"""配備後の主要経路を1コマンドで確認するスモークテスト。

front / backend の /api/healthz、front 経由のログイン・管理 API 401・操作ログ、
操作を起こさない試験イベントの受理と記録を確認する。--require-preview を付けた
場合は、ライブ表示の視聴トークン（POST /api/preview/token）も確認する。
--stop-start を付けた場合だけ Cloud SQL の停止→起動後の復帰も確認する。
結果は OK / NG / 未確認の表で表示し、NG が1つでもあれば終了コード 1 を返す。

値（パスワード・鍵・ID トークン）は引数か SMOKE_* 環境変数で受け取り、保存
しない。クラウドでは HTTPS か、localhost に立てた gcloud proxy を使う。

使い方:
    # ローカル（認証なしの compose を明示的に許可する）
    python3 scripts/smoke/smoke_test.py --allow-auth-disabled \\
        --front-url http://127.0.0.1:5173 --backend-url http://127.0.0.1:8080

    # 認証あり（値は環境変数で渡す。コマンドラインに実値を書かない）
    export SMOKE_ADMIN_PASSWORD=... SMOKE_INTERNAL_API_KEY=...
    python3 scripts/smoke/smoke_test.py \\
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
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

OK = "OK"
NG = "NG"
UNKNOWN = "未確認"

DEFAULT_TIMEOUT = 15.0
DEFAULT_WAIT = 60
DEFAULT_STOP_START_TIMEOUT = 600
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# 実在するカメラ・モーションに紐付かない値を使い、操作や中継キューへの追加を
# 起こさないことを保証する（どちらも未登録なので rejected + FAILED ログのみ）。
TEST_CAMERA_ID = "smoke-test-camera"
TEST_MOTION_CODE = "SMOKE_TEST_UNBOUND"


@dataclass
class Check:
    name: str
    result: str
    detail: str


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """認証ヘッダーや Cookie を別の宛先へ転送しないよう、リダイレクトを追わない。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class LocalhostSecureCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    """ローカルホストへの HTTP でも Secure Cookie を送る。

    Cloud Run の front は HTTPS で `Secure` 付きの Cookie を返すため、
    `gcloud run services proxy`（http://127.0.0.1）経由では標準の CookieJar が
    Cookie を送らず 401 になる。ブラウザと同じく localhost は Secure Context
    として扱う。非ローカルの HTTP は ensure_safe_url で拒否しているので、
    ここで許可するのは LOCAL_HOSTS だけにする。
    """

    def return_ok_secure(self, cookie, request):  # noqa: ANN001
        if cookie.secure and request.type == "http":
            host = urllib.parse.urlparse(request.get_full_url()).hostname or ""
            if host in LOCAL_HOSTS:
                return True
        return super().return_ok_secure(cookie, request)


def new_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(
            http.cookiejar.CookieJar(policy=LocalhostSecureCookiePolicy())
        ),
        NoRedirect(),
    )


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


def ensure_safe_url(url: str, name: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and (parsed.hostname or "") in LOCAL_HOSTS:
        return
    raise SystemExit(
        f"NG: {name} は HTTPS か localhost/127.0.0.1 の HTTP を指定してください（指定値: {url}）"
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
        status, _, text = request(
            opener, "GET", f"{url}/api/healthz", headers=headers, timeout=5
        )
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
    front = args.front_url.rstrip("/")
    backend = args.backend_url.rstrip("/")
    ensure_safe_url(front, "front URL")
    ensure_safe_url(backend, "backend URL")

    token = args.id_token or os.environ.get("SMOKE_ID_TOKEN", "")
    # ID トークンは front にだけ付ける。backend（別サービス）へ転送しない。
    front_headers = {"Authorization": f"Bearer {token}"} if token else {}
    internal_key = args.internal_api_key or os.environ.get("SMOKE_INTERNAL_API_KEY", "")
    admin_password = args.admin_password or os.environ.get("SMOKE_ADMIN_PASSWORD", "")

    checks: list[Check] = []
    front_session = new_opener()
    front_anonymous = new_opener()
    backend_session = new_opener()

    checks.append(check_healthz(front_session, "front /api/healthz", front, front_headers, args.wait))
    checks.append(
        check_healthz(backend_session, "backend /api/healthz", backend, {}, args.wait)
    )

    # 認証状態とログインは、ブラウザと同じく front の /api 経由で確認する。
    status, me, _ = request(
        front_session, "GET", f"{front}/api/auth/me", headers=front_headers
    )
    auth_enabled: bool | None = None
    if status != 200:
        checks.append(Check("認証設定", NG, f"front 経由の /api/auth/me が HTTP {status}"))
    else:
        auth_enabled = bool(me.get("authEnabled"))
        if auth_enabled:
            checks.append(Check("認証設定", OK, "authEnabled=true"))
        elif args.allow_auth_disabled:
            checks.append(Check("認証設定", UNKNOWN, "認証が無効（--allow-auth-disabled で許可）"))
        else:
            checks.append(
                Check("認証設定", NG, "認証が無効（本番では NG。ローカルは --allow-auth-disabled）")
            )

    logged_in: bool | None = None
    if auth_enabled is None:
        checks.append(Check("ログイン", UNKNOWN, "認証状態を取得できません"))
    elif not auth_enabled:
        checks.append(Check("ログイン", UNKNOWN, "認証が無効"))
    elif not admin_password:
        # 認証が有効なのに資格情報が無いと、ログインとログ確認を省いて
        # 成功に見えてしまうため NG にする。
        checks.append(Check("ログイン", NG, "SMOKE_ADMIN_PASSWORD 未設定（認証あり）"))
    else:
        status, login, _ = request(
            front_session,
            "POST",
            f"{front}/api/auth/login",
            body={"password": admin_password},
            headers=front_headers,
        )
        logged_in = status == 200 and bool(login.get("authenticated"))
        checks.append(Check("ログイン", OK if logged_in else NG, f"HTTP {status}"))

    # 未ログインの管理 API も front 経由（proxy が壊れていればここで落ちる）。
    if auth_enabled is None:
        checks.append(Check("未ログインの管理 API 401", UNKNOWN, "認証状態を取得できません"))
    elif not auth_enabled:
        checks.append(Check("未ログインの管理 API 401", UNKNOWN, "認証が無効"))
    else:
        status, _, _ = request(
            front_anonymous, "GET", f"{front}/api/cameras", headers=front_headers
        )
        checks.append(
            Check(
                "未ログインの管理 API 401",
                OK if status == 401 else NG,
                f"HTTP {status}",
            )
        )

    # ライブ表示の視聴トークン（--require-preview）。読み取りだけで、
    # 認識サービスへは接続せず、トークンの値も表示しない。
    if not args.require_preview:
        checks.append(
            Check("ライブ表示の視聴トークン", UNKNOWN, "--require-preview 未指定（任意）")
        )
    elif auth_enabled is None:
        checks.append(Check("ライブ表示の視聴トークン", UNKNOWN, "認証状態を取得できません"))
    elif not auth_enabled:
        checks.append(
            Check("ライブ表示の視聴トークン", UNKNOWN, "認証が無効（トークンは発行されない構成）")
        )
    elif logged_in is not True:
        checks.append(Check("ライブ表示の視聴トークン", NG, "ログインできないため確認できません"))
    else:
        # セッションなしでは 401（既存の管理 API 401 と同じ扱い）。
        status, _, _ = request(
            front_anonymous, "POST", f"{front}/api/preview/token", headers=front_headers
        )
        checks.append(
            Check("未ログインの視聴トークン 401", OK if status == 401 else NG, f"HTTP {status}")
        )
        status, preview, _ = request(
            front_session, "POST", f"{front}/api/preview/token", headers=front_headers
        )
        checks.append(check_preview_token(status, preview))

    # 未登録のカメラ・モーションで送る。紐付けが無いため操作は実行されず、
    # rejected と FAILED ログだけが残る。
    event_id = f"smoke-{int(time.time() * 1000)}"
    detected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    detection_headers = {"X-API-Key": internal_key} if internal_key else {}
    status, detection, _ = request(
        backend_session,
        "POST",
        f"{backend}/internal/detections",
        body={
            "event_id": event_id,
            "camera_id": TEST_CAMERA_ID,
            "motion_code": TEST_MOTION_CODE,
            "confidence": 0.5,
            "detected_at": detected_at,
        },
        headers=detection_headers,
    )
    detection_status = detection.get("status", "")
    accepted = status == 200 and detection_status == "rejected"
    checks.append(
        Check(
            "検出イベントの送信（操作なし）",
            OK if accepted else NG,
            f"HTTP {status} status={detection_status or '-'}"
            + ("（INTERNAL_API_KEY が必要な可能性）" if status == 401 else ""),
        )
    )

    if not accepted:
        checks.append(Check("操作ログへの記録", UNKNOWN, "検出イベントが rejected になりません"))
    elif auth_enabled and not admin_password:
        checks.append(Check("操作ログへの記録", NG, "パスワード未設定でログインできないため確認できません"))
    elif auth_enabled is None:
        checks.append(Check("操作ログへの記録", UNKNOWN, "認証状態を取得できません"))
    else:
        status, logs, _ = request(
            front_session, "GET", f"{front}/api/logs?limit=200", headers=front_headers
        )
        found = False
        if status == 200:
            for item in logs.get("logs", []):
                if item.get("eventId") == event_id:
                    found = item.get("status") == "FAILED" and not item.get("actionId")
                    break
        checks.append(
            Check(
                "操作ログへの記録（front 経由）",
                OK if found else NG,
                f"HTTP {status} event_id={event_id}",
            )
        )

    if not args.stop_start:
        checks.append(Check("停止→起動後の復帰", UNKNOWN, "--stop-start 未指定（任意）"))
    elif not (args.project and args.region and args.sql_instance):
        checks.append(
            Check("停止→起動後の復帰", UNKNOWN, "--project/--region/--sql-instance が必要")
        )
    else:
        checks.append(check_stop_start(args))

    print_table(checks)
    failed = sum(1 for check in checks if check.result == NG)
    print()
    if failed:
        print(f"NG が {failed} 件あります。上の表の詳細を確認してください")
        return 1
    print("NG はありません（未確認の項目は状況に応じて手動で確認してください）")
    return 0


def check_preview_token(status: int, payload: dict) -> Check:
    """視聴トークンの応答を確認する。トークンの値は detail に出さない。

    `--require-preview` を付けたときだけ呼ぶ。503 は設定漏れ
    （PREVIEW_WS_URL・認識の公開・ログインのいずれか）として NG にする。
    """
    name = "ライブ表示の視聴トークン"
    if status == 503:
        return Check(
            name,
            NG,
            "HTTP 503（PREVIEW_WS_URL・認識の公開・ログインのいずれかが未設定）",
        )
    if status == 401:
        return Check(name, NG, "HTTP 401（ログインセッションがありません）")
    if status != 200:
        return Check(name, NG, f"HTTP {status}")
    url = str(payload.get("url") or "")
    ttl = payload.get("ttlSeconds")
    problems = []
    if not url.startswith("wss://"):
        problems.append(f"url が wss:// でない（{url or '空'}）")
    if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0:
        problems.append(f"ttlSeconds が正の整数でない（{ttl}）")
    if problems:
        return Check(name, NG, "HTTP 200 " + "; ".join(problems))
    return Check(name, OK, f"HTTP 200 url={url} ttlSeconds={ttl}")


def sql_activation_policy(args: argparse.Namespace, instance: str) -> str:
    result = subprocess.run(
        [
            "gcloud",
            "sql",
            "instances",
            "describe",
            instance,
            "--project",
            args.project,
            "--format=value(settings.activationPolicy)",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise OSError((result.stderr or result.stdout).strip())
    return result.stdout.strip()


def patch_sql_policy(args: argparse.Namespace, instance: str, policy: str) -> None:
    subprocess.run(
        [
            "gcloud",
            "sql",
            "instances",
            "patch",
            instance,
            "--project",
            args.project,
            "--activation-policy",
            policy,
            "--quiet",
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=True,
    )


def wait_sql_policy(
    args: argparse.Namespace, instance: str, policy: str, seconds: int
) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if sql_activation_policy(args, instance) == policy:
                return True
        except OSError:
            pass
        time.sleep(5)
    return False


def check_stop_start(args: argparse.Namespace) -> Check:
    """Cloud SQL を停止→起動し、healthz の復帰まで確認する。

    停止は RUNNABLE のままなので、settings.activationPolicy で判定する。
    途中で失敗しても元の設定へ戻し、戻せない場合は手動対応を明記する。
    実際の課金・停止を伴うため、軍曹が --stop-start を明示した場合だけ動く。
    """
    instance = args.sql_instance
    try:
        original = sql_activation_policy(args, instance) or "ALWAYS"
    except (OSError, subprocess.SubprocessError) as error:
        return Check("停止→起動後の復帰", NG, f"gcloud describe に失敗: {error}")

    if original == "NEVER":
        return Check(
            "停止→起動後の復帰",
            UNKNOWN,
            "すでに停止中（activationPolicy=NEVER）。先に起動するか、別の検証で確認してください",
        )

    stopped = False
    try:
        patch_sql_policy(args, instance, "NEVER")
        stopped = True
        if not wait_sql_policy(
            args, instance, "NEVER", args.stop_start_timeout
        ):
            return Check(
                "停止→起動後の復帰",
                NG,
                _restore_note(args, instance, original, "停止設定（NEVER）になりません"),
            )
        # 実際に DB が止まり backend が unhealthy になることを確認する。
        if not wait_for_unhealthy(args, args.backend_url.rstrip("/"), args.wait):
            return Check(
                "停止→起動後の復帰",
                NG,
                _restore_note(
                    args, instance, original,
                    "停止中に backend の /api/healthz が 503（storage is unavailable）になりません",
                ),
            )
        patch_sql_policy(args, instance, "ALWAYS")
        if not wait_sql_policy(
            args, instance, "ALWAYS", args.stop_start_timeout
        ):
            return Check(
                "停止→起動後の復帰",
                NG,
                _restore_note(args, instance, original, "起動設定（ALWAYS）に戻りません"),
            )
        deadline = time.time() + args.wait
        opener = new_opener()
        while time.time() < deadline:
            status, _, _ = request(opener, "GET", f"{args.backend_url.rstrip('/')}/api/healthz")
            if status == 200:
                return Check("停止→起動後の復帰", OK, "停止→起動後に /api/healthz 200")
            time.sleep(2)
        return Check("停止→起動後の復帰", NG, "起動後に /api/healthz が戻りません")
    except (OSError, subprocess.SubprocessError) as error:
        note = _restore_note(args, instance, original, f"gcloud 実行に失敗: {error}")
        return Check("停止→起動後の復帰", NG, note)
    finally:
        # 例外でも、停止したままにしない（元の設定が ALWAYS なら戻す）。
        if stopped and original == "ALWAYS":
            try:
                if sql_activation_policy(args, instance) != "ALWAYS":
                    patch_sql_policy(args, instance, "ALWAYS")
            except (OSError, subprocess.SubprocessError):
                pass


def wait_for_unhealthy(args: argparse.Namespace, backend_url: str, seconds: int) -> bool:
    """停止中に backend が DB 不通の 503 を返すことを待つ。

    通信断（status 0）や 401 は停止の証拠にならない。503 でも本文が
    「storage is unavailable」のときだけ、backend 固有の DB 不通とみなす
    （汎用の 503 を誤って停止と扱わない）。"""
    deadline = time.time() + seconds
    opener = new_opener()
    while time.time() < deadline:
        status, payload, text = request(
            opener, "GET", f"{backend_url}/api/healthz", timeout=5
        )
        error_text = str(payload.get("error") or payload.get("message") or text)
        if status == 503 and "storage is unavailable" in error_text:
            return True
        time.sleep(2)
    return False


def _restore_note(
    args: argparse.Namespace, instance: str, original: str, message: str
) -> str:
    """失敗時に元の設定へ戻し、結果をメッセージにする。"""
    try:
        if sql_activation_policy(args, instance) != original:
            patch_sql_policy(args, instance, original)
        return f"{message}（activationPolicy={original} に戻しました）"
    except (OSError, subprocess.SubprocessError):
        return (
            f"{message}。activationPolicy を {original} に戻せません。"
            f" 手動で `gcloud sql instances patch {instance} --project {args.project} --activation-policy={original}` を実行してください"
        )


def print_table(checks: list[Check]) -> None:
    name_width = max(len("項目"), *(len(check.name) for check in checks))
    print(f"{'項目'.ljust(name_width)}  結果  詳細")
    print(f"{'-' * name_width}  ----  {'-' * 40}")
    for check in checks:
        print(f"{check.name.ljust(name_width)}  {check.result.ljust(4)}  {check.detail}")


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
    parser.add_argument(
        "--allow-auth-disabled",
        action="store_true",
        help="認証が無効なローカル環境を意図した検証として許可する（本番では付けない）",
    )
    parser.add_argument("--wait", type=int, default=DEFAULT_WAIT, help="healthz の待ち時間（秒）")
    parser.add_argument(
        "--require-preview",
        action="store_true",
        help="ライブ表示の視聴トークン（POST /api/preview/token）も確認する。503 は NG",
    )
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
        default=DEFAULT_STOP_START_TIMEOUT,
        help="停止・起動それぞれの待ち時間（秒）",
    )
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
