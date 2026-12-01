#!/usr/bin/env python3
"""認識結果の見本から操作記録までの流れを、起動済みの backend で確認する統合テスト。

- 見本 JSON（既定: scripts/integration/detection-sample.json）を POST /internal/detections に送る
- 操作が実行され、action_logs に記録が残ることを GET /api/logs で確認する
- 同じ event_id をもう一度送り、status が duplicate になることを確認する
- 実行前に見本のモーションの既存の紐付けを取得し、既存があればテストは上書きせずに中断する
  （API では isEnabled や last_executed_at を元の値に戻せないため）
- 既存が無ければ、テストで作った紐付けを成功・失敗どちらでも終了時に削除する
  （作成の応答を受け取れなかった場合も、一覧から探して削除する）

外部ネットワーク・実機・Tuya の実認証情報は使わない。docker compose（issue #2 の構成）で
起動した backend に対して実行する。

使い方:
    docker compose up -d --build
    python3 scripts/integration/detection_flow.py --wait 120
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = os.environ.get("API_BASE_URL", "http://127.0.0.1:8080")
DEFAULT_SAMPLE = Path(__file__).with_name("detection-sample.json")
# 見本のモーションを実行する既存アクション（compose の初期データ）。
ACTION_ID = "action-plug-a-on"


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


def cleanup_binding(base_url: str, motion_id: str) -> bool:
    """テストで作った紐付けを探して削除する。失敗したらメッセージを出して False を返す。

    作成 POST の応答を受け取れなかった場合でも消せるよう、id を覚えるのではなく
    実行後の一覧から対象モーションの紐付けを探す。
    """
    status, body = request(base_url, "GET", "/api/bindings")
    if status != 200:
        print(f"NG: 紐付けの後片付けができません（一覧を取得できません, HTTP {status}）: {json.dumps(body, ensure_ascii=False)}", file=sys.stderr)
        return False
    binding = next((item for item in body.get("bindings", []) if item.get("motionId") == motion_id), None)
    if binding is None:
        return True
    binding_id = binding.get("id")
    if not binding_id:
        print("NG: 紐付けの id が分からず削除できません", file=sys.stderr)
        return False
    status, body = request(base_url, "DELETE", f"/api/bindings/{binding_id}")
    if status not in (200, 204):
        print(f"NG: テストで作った紐付けを削除できませんでした (HTTP {status}): {json.dumps(body, ensure_ascii=False)}", file=sys.stderr)
        return False
    print("テストで作った紐付けを削除しました")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"backend の URL（既定: {DEFAULT_BASE_URL}）")
    parser.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE, help="認識結果の見本 JSON")
    parser.add_argument("--wait", type=int, default=0, help="起動を待つ秒数（0 なら待たない）")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    if args.wait:
        wait_until_ready(base_url, args.wait)

    sample = json.loads(args.sample.read_text(encoding="utf-8"))
    # 再実行しても duplicate にならないよう、event_id を毎回ずらす。
    event_id = f"{sample['event_id']}-{time.time_ns()}"
    sample["event_id"] = event_id

    # 見本のモーションに操作を割り当てる（同じ割り当ての再送は上書き）。
    # /internal/detections はモーションの code を受け取るが、バインディングは id を使う。
    status, motions = request(base_url, "GET", "/api/motions")
    if status != 200:
        fail("モーション一覧を取得できません", status, motions)
    motion = next((item for item in motions.get("motions", []) if item.get("code") == sample["motion_code"]), None)
    if motion is None:
        fail(f"motion_code={sample['motion_code']} のモーションが登録されていません", status, motions)

    # 既存の紐付けは API で完全には元へ戻せない（isEnabled を無効のまま保てず、
    # last_executed_at も任意の値に戻せない）。そのため、既存があれば上書きせずに中断する。
    original = find_binding(base_url, motion["id"])
    if original is not None:
        fail(
            "対象モーションには既に紐付けがあるため、実行せずに中断しました"
            f" (motionId={motion['id']}, actionId={original.get('actionId')},"
            f" cameraId={original.get('cameraId') or '(なし)'}, isEnabled={original.get('isEnabled')})。"
            " 既存の紐付けを変えないため、まっさらな DB で実行するか、紐付けを削除してから実行してください"
        )

    create_attempted = False
    cleanup_failed = False
    try:
        create_attempted = True
        try:
            status, body = request(
                base_url,
                "POST",
                "/api/bindings",
                {"motionId": motion["id"], "actionId": ACTION_ID},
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
    finally:
        if create_attempted:
            if not cleanup_binding(base_url, motion["id"]):
                cleanup_failed = True

    if cleanup_failed:
        return 1
    print(f"OK: event_id={event_id} で操作ログ SUCCESS を記録し、再送は duplicate になりました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
