#!/usr/bin/env python3
"""認識結果の見本から操作記録までの流れを、テスト専用の backend で確認する統合テスト。

既定では docker compose でテスト専用のプロジェクト（DB・backend・mock-ir、空きポート）を
起動して実行し、終了時に `docker compose down -v` で削除する。共有の開発 DB には書き込まない。

- 見本 JSON（既定: scripts/integration/detection-sample.json）を POST /internal/detections に送る
- 操作が実行され、action_logs に記録が残ることを GET /api/logs で確認する
- 同じ event_id をもう一度送り、status が duplicate になることを確認する
- 紐付けの無いモーションを1件送り、status が rejected で操作が実行されず、
  FAILED の操作ログだけが残ることを確認する（紐付けは作らない・変えない）
- テスト専用のアクションを作り、そのアクションを指す紐付けだけを成功・失敗どちらでも
  終了時に削除する（作成の応答を受け取れなかった場合も actionId で判定する）

外部ネットワーク・実機・Tuya の実認証情報は使わない。Docker と Docker Compose v2 が必要。
起動済みの backend を使うのは --base-url または環境変数 API_BASE_URL を指定した場合だけ。
その backend の DB には、テスト用のアクションと紐付けを一時的に作る（既存の紐付けがあれば
実行せず中断し、テストで作ったものだけ終了時に削除する）。Docker が無い環境ではこの指定を使う。

専用スタックの起動や readiness の待機に失敗した場合も、作られたスタックを down -v で片付ける。
down -v に失敗した場合は警告を出し、終了コード 1 で終わる。

使い方:
    python3 scripts/integration/detection_flow.py
    python3 scripts/integration/detection_flow.py --base-url http://127.0.0.1:8080 --wait 120
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_SAMPLE = Path(__file__).with_name("detection-sample.json")


def request(base_url: str, method: str, path: str, body: dict | None = None, timeout: float = 10) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            return error.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return error.code, {"body": raw.decode(errors="replace")}


def wait_until_ready(base_url: str, seconds: int) -> None:
    deadline = time.time() + seconds
    last_error = "no attempt"
    while time.time() < deadline:
        try:
            status, _ = request(base_url, "GET", "/healthz", timeout=2)
            if status == 200:
                return
            last_error = f"healthz returned {status}"
        except OSError as error:  # 接続不可は起動待ちとして扱う
            last_error = str(error)
        time.sleep(1)
    raise SystemExit(f"backend が {seconds} 秒以内に応答しません: {last_error}")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_isolated_backend() -> tuple[str, Callable[[], None]]:
    """テスト専用の compose プロジェクト（db・backend・mock-ir）を起動する。"""
    root = Path(__file__).resolve().parents[2]
    project = f"remo-trace-integration-{time.time_ns()}"
    backend_port = free_port()
    env = dict(os.environ)
    env.update(
        {
            "COMPOSE_PROJECT_NAME": project,
            "BACKEND_PORT": str(backend_port),
            "MOCK_IR_PORT": str(free_port()),
            "FRONT_PORT": str(free_port()),
        }
    )

    def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                ["docker", "compose", *args],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
                check=check,
            )
        except FileNotFoundError:
            raise SystemExit("NG: docker が見つかりません。--base-url で起動済み backend を指定してください")
        except subprocess.TimeoutExpired:
            raise SystemExit("NG: テスト用 backend の docker compose がタイムアウトしました")
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or "").strip()
            raise SystemExit(f"NG: テスト用 backend を起動できません: {detail}")

    base_url = f"http://127.0.0.1:{backend_port}"

    def stop() -> bool:
        """専用スタックを削除する。失敗したら警告を出して False を返す。"""
        try:
            result = compose("down", "-v", check=False)
            failed = result.returncode != 0
        except SystemExit:
            failed = True
        if failed:
            print(
                f"NG: テスト専用スタック（プロジェクト {project}）を削除できませんでした。"
                f" 残っている場合は docker compose -p {project} down -v を実行してください",
                file=sys.stderr,
            )
            return False
        return True

    # up が途中で失敗しても、作られたコンテナ・ネットワーク・ボリュームを片付ける。
    try:
        compose("up", "-d", "db", "backend")
    except SystemExit:
        stop()
        raise

    return base_url, stop


def check_unbound_detection_is_rejected(base_url: str, bound_motion_ids: set[str]) -> str:
    """紐付けの無いモーションが rejected になり、FAILED ログだけ残ることを確認する。

    紐付けは作成も変更もしないため、終了時の復元処理とは独立している。
    """
    status, body = request(base_url, "GET", "/api/motions")
    if status != 200:
        fail("モーション一覧を取得できません", status, body)
    candidate = next(
        (item for item in body.get("motions", []) if item.get("id") not in bound_motion_ids),
        None,
    )
    if candidate is None:
        fail("紐付けの無いモーションが無いため、rejected の確認ができません")

    event_id = f"integration-unbound-{time.time_ns()}"
    payload = {
        "event_id": event_id,
        "camera_id": "demo-camera-1",
        "motion_code": candidate["code"],
        "confidence": 0.9,
        "detected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    status, response = request(base_url, "POST", "/internal/detections", payload)
    if status != 200 or response.get("status") != "rejected":
        fail("紐付けの無いモーションの検出が rejected になりません", status, response)

    log = response.get("log") or {}
    if log.get("eventId") != event_id or log.get("status") != "FAILED":
        fail("rejected の操作ログが FAILED として返りません", status, response)
    if log.get("actionId"):
        fail("紐付けが無いのに操作が実行されました", status, response)

    status, logs = request(base_url, "GET", "/api/logs?limit=100")
    if status != 200:
        fail("操作ログを取得できません", status, logs)
    stored = [item for item in logs.get("logs", []) if item.get("eventId") == event_id]
    if not stored or stored[0].get("status") != "FAILED":
        fail(f"action_logs に {event_id} の FAILED 記録が残っていません", status, logs)
    if stored[0].get("actionId"):
        fail("紐付けが無いのに操作ログへ actionId が記録されました", status, logs)
    return event_id


def fail(message: str, status: int | None = None, body: dict | None = None) -> None:
    detail = message
    if status is not None:
        detail += f" (HTTP {status})"
    if body:
        detail += f": {json.dumps(body, ensure_ascii=False)}"
    raise SystemExit(f"NG: {detail}")


def find_binding(base_url: str, motion_id: str) -> dict | None:
    """対象モーションの既存の紐付けを返す（無ければ None）。"""
    status, body = request(base_url, "GET", "/api/bindings")
    if status != 200:
        fail("紐付け一覧を取得できません", status, body)
    return next((item for item in body.get("bindings", []) if item.get("motionId") == motion_id), None)


def create_test_action(base_url: str) -> dict:
    """テスト専用のアクションを作る。紐付けの所有者をこの id で判定する。"""
    status, body = request(base_url, "GET", "/api/appliances")
    if status != 200:
        fail("アプライアンス一覧を取得できません", status, body)
    appliances = [item for item in body.get("appliances", []) if item.get("controlProvider") == "TUYA"]
    if not appliances:
        fail("テスト用アクションを作れる TUYA のアプライアンスがありません", status, body)
    name = f"integration-test-{time.time_ns()}"
    try:
        status, body = request(
            base_url,
            "POST",
            "/api/actions",
            {
                "applianceId": appliances[0]["id"],
                "name": name,
                "providerType": "TUYA",
                "params": {"deviceIdEnv": "PLUG_A_ID", "switchCode": "switch", "value": True},
            },
        )
    except OSError as error:
        delete_action_by_name(base_url, name)
        fail("テスト用アクションの作成中に接続が切れました", None, {"error": str(error)})
    if status not in (200, 201):
        fail("テスト用アクションを作成できません", status, body)
    return body


def delete_action_by_name(base_url: str, name: str) -> None:
    """名前でテスト用アクションを探して削除する（作成の応答を失ったとき用）。"""
    status, body = request(base_url, "GET", "/api/actions")
    if status != 200:
        return
    for action in body.get("actions", []):
        if action.get("name") == name and action.get("id"):
            request(base_url, "DELETE", f"/api/actions/{action['id']}")
            return


def cleanup_test(base_url: str, motion_id: str, action_id: str) -> bool:
    """テストで作った紐付けとアクションを片付ける。失敗したら False を返す。

    作成 POST の応答を失った場合でも、紐付けの actionId がテスト用アクションと
    一致するときだけ削除する。別のアクションを指す紐付けには触れない。
    """
    ok = True
    status, body = request(base_url, "GET", "/api/bindings")
    if status != 200:
        print(
            f"NG: 紐付けを確認できません (HTTP {status}): {json.dumps(body, ensure_ascii=False)}"
            "。テストで作った紐付けが残っていないか GET /api/bindings で確認してください",
            file=sys.stderr,
        )
        ok = False
    else:
        binding = next((item for item in body.get("bindings", []) if item.get("motionId") == motion_id), None)
        if binding is not None and binding.get("actionId") == action_id:
            binding_id = binding.get("id")
            if not binding_id:
                print("NG: テストで作った紐付けの id が分からず削除できません", file=sys.stderr)
                ok = False
            else:
                status, body = request(base_url, "DELETE", f"/api/bindings/{binding_id}")
                if status in (200, 204):
                    print("テストで作った紐付けを削除しました")
                else:
                    print(f"NG: テストで作った紐付けを削除できませんでした (HTTP {status}): {json.dumps(body, ensure_ascii=False)}", file=sys.stderr)
                    ok = False
        elif binding is not None:
            print(
                f"注意: 対象モーションの紐付けはテスト用アクション（{action_id}）ではなく"
                f" {binding.get('actionId')} を指しているため、削除しません。"
                " テストで作った紐付けか確認する場合は GET /api/bindings と操作ログを見てください",
                file=sys.stderr,
            )
    # テスト用アクションを削除する（残っていれば、それを指す紐付けも一緒に消える）
    status, body = request(base_url, "DELETE", f"/api/actions/{action_id}")
    if status not in (200, 204):
        print(f"NG: テスト用アクションを削除できませんでした (HTTP {status}): {json.dumps(body, ensure_ascii=False)}", file=sys.stderr)
        ok = False
    return ok


def run_flow(base_url: str, sample_path: Path) -> int:
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    # 再実行しても duplicate にならないよう、event_id を毎回ずらす。
    event_id = f"{sample['event_id']}-{time.time_ns()}"
    sample["event_id"] = event_id

    # /internal/detections はモーションの code を受け取るが、バインディングは id を使う。
    status, motions = request(base_url, "GET", "/api/motions")
    if status != 200:
        fail("モーション一覧を取得できません", status, motions)
    motion = next((item for item in motions.get("motions", []) if item.get("code") == sample["motion_code"]), None)
    if motion is None:
        fail(f"motion_code={sample['motion_code']} のモーションが登録されていません", status, motions)

    # 既存の紐付けは API で完全には元へ戻せない（isEnabled を無効のまま保てず、
    # last_executed_at も任意の値に戻せない）。--base-url で共有 backend を指定した
    # 場合に既存があれば、上書きせずに中断する。
    original = find_binding(base_url, motion["id"])
    if original is not None:
        fail(
            "対象モーションには既に紐付けがあるため、実行せずに中断しました"
            f" (motionId={motion['id']}, actionId={original.get('actionId')},"
            f" cameraId={original.get('cameraId') or '(なし)'}, isEnabled={original.get('isEnabled')})。"
            " 既存の紐付けを変えないため、この backend ではテストを実行しません。"
            " テストする場合は API_BASE_URL を解除して --base-url を付けずに専用スタックで実行するか、"
            "対象モーションの紐付けを削除してから実行してください"
        )

    create_attempted = False
    cleanup_failed = False
    test_action = create_test_action(base_url)
    try:
        create_attempted = True
        try:
            status, body = request(
                base_url,
                "POST",
                "/api/bindings",
                {"motionId": motion["id"], "actionId": test_action["id"]},
            )
        except OSError as error:
            fail("紐付けの作成中に接続が切れました", None, {"error": str(error)})
        if status not in (200, 201):
            fail("バインディングを作成できません", status, body)

        status, first = request(base_url, "POST", "/internal/detections", sample)
        if status != 200 or first.get("status") != "executed":
            fail("認識結果の見本が実行されません", status, first)
        log = first.get("log") or {}
        if log.get("eventId") != event_id or log.get("status") != "SUCCESS":
            fail("操作ログが成功として返りません", status, first)

        status, logs = request(base_url, "GET", "/api/logs?limit=100")
        if status != 200:
            fail("操作ログを取得できません", status, logs)
        stored = [item for item in logs.get("logs", []) if item.get("eventId") == event_id]
        if not stored or stored[0].get("status") != "SUCCESS":
            fail(f"action_logs に {event_id} の記録が残っていません", status, logs)

        status, second = request(base_url, "POST", "/internal/detections", sample)
        if status != 200 or second.get("status") != "duplicate":
            fail("同じ event_id の再送が duplicate になりません", status, second)

        # 紐付けの無いモーションの検出は rejected になり、操作は実行されず
        # FAILED ログだけが残る。紐付けは作成しないので後片付けの対象外。
        status, bindings = request(base_url, "GET", "/api/bindings")
        if status != 200:
            fail("紐付け一覧を取得できません", status, bindings)
        bound_motion_ids = {
            item.get("motionId") for item in bindings.get("bindings", [])
        }
        rejected_event_id = check_unbound_detection_is_rejected(
            base_url, bound_motion_ids
        )
    finally:
        if create_attempted:
            if not cleanup_test(base_url, motion["id"], test_action["id"]):
                cleanup_failed = True

    if cleanup_failed:
        return 1
    print(
        f"OK: event_id={event_id} で操作ログ SUCCESS を記録し、再送は duplicate になりました。"
        f" 紐付けの無い検出（{rejected_event_id}）は rejected で FAILED ログのみ残りました"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.environ.get("API_BASE_URL") or None, help="起動済み backend の URL（省略時はテスト専用の compose スタックを起動）")
    parser.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE, help="認識結果の見本 JSON")
    parser.add_argument("--wait", type=int, default=0, help="--base-url の backend を待つ秒数（0 なら待たない）")
    args = parser.parse_args()

    stop_backend = None
    exit_code = 1
    try:
        if args.base_url:
            base_url = args.base_url.rstrip("/")
            if args.wait:
                wait_until_ready(base_url, args.wait)
        else:
            base_url, stop_backend = start_isolated_backend()
            print(f"テスト専用の backend を起動しました: {base_url}")
            # readiness の待機中に失敗しても、下の finally で専用スタックを片付ける。
            wait_until_ready(base_url, 180)
        exit_code = run_flow(base_url, args.sample)
    finally:
        if stop_backend is not None and not stop_backend():
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
