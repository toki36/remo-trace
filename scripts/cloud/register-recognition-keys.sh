#!/usr/bin/env bash
# 認識サービスの HMAC 鍵 (recognition-ingest-keys) を Secret Manager に登録する。
# Cloud Shell で実行する。値は画面に出さない（docs/DEPLOY.md §3.3、§6.7）。
#
# 使い方:
#   bash scripts/cloud/register-recognition-keys.sh [--kid k1] [--project remo-trace] [--add]
#
#   --kid      登録する kid。小文字英数字 1〜16 文字（既定 k1）
#   --project  GCP プロジェクト（既定は gcloud の現在の設定）
#   --add      既に鍵一覧がある場合に、kid を追記する（ローテーション）。
#              指定しない場合、一覧が既にあれば何もせず終了する
#
# 秘密の値（家の CLOUD_TOKEN_SECRET に設定する値）は、画面に出さず、
# 権限 600 のファイルに書く。家へ渡したら、そのファイルを削除する。
set -euo pipefail
umask 077

KID="k1"
PROJECT=""
ADD="false"
SECRET_NAME="recognition-ingest-keys"

while [ $# -gt 0 ]; do
  case "$1" in
    --kid) KID="${2:-}"; shift 2 ;;
    --project) PROJECT="${2:-}"; shift 2 ;;
    --add) ADD="true"; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "不明な引数: $1" >&2; exit 2 ;;
  esac
done

if ! [[ "${KID}" =~ ^[a-z0-9]{1,16}$ ]]; then
  echo "kid は小文字英数字 1〜16 文字にしてください（認識側の検証と同じ）: ${KID}" >&2
  exit 2
fi
for cmd in gcloud openssl python3; do
  command -v "${cmd}" >/dev/null || { echo "${cmd} が見つかりません" >&2; exit 1; }
done

gc() {
  if [ -n "${PROJECT}" ]; then gcloud --project "${PROJECT}" "$@"; else gcloud "$@"; fi
}

# 秘密の入れ物があるか確認する（terraform apply 前なら無い）
if ! gc secrets describe "${SECRET_NAME}" >/dev/null 2>&1; then
  echo "${SECRET_NAME} がありません。先に infra の terraform apply を実行してください。" >&2
  exit 1
fi

# 既存の版（有効なもの）があるか
existing=""
if gc secrets versions list "${SECRET_NAME}" --filter="state=ENABLED" --limit=1 --format="value(name)" 2>/dev/null | grep -q .; then
  existing="$(gc secrets versions access latest --secret="${SECRET_NAME}" 2>/dev/null || true)"
fi

if [ -n "${existing}" ] && [ "${ADD}" != "true" ]; then
  echo "${SECRET_NAME} には既に鍵一覧があります。何も変更していません。" >&2
  echo "kid を追記する場合は --add を付けてください（既存の kid は変わりません）。" >&2
  exit 3
fi

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}"' EXIT
new_secret="$(openssl rand -hex 32)"
secret_file="./recognition-token-secret-${KID}.txt"

# 既存の一覧に kid を足して、改行なしの JSON を作る。値は環境変数で渡し、引数に出さない
EXISTING_JSON="${existing}" NEW_KID="${KID}" NEW_SECRET="${new_secret}" python3 - "${tmp_dir}/keys.json" <<'PY'
import json, os, sys
existing = os.environ.get("EXISTING_JSON", "").strip()
data = json.loads(existing) if existing else {}
if not isinstance(data, dict):
    sys.exit("既存の鍵一覧が JSON のオブジェクトではありません。中止します。")
kid = os.environ["NEW_KID"]
if kid in data:
    sys.exit(f"kid {kid} は既にあります。別の kid を指定してください。中止します。")
data[kid] = os.environ["NEW_SECRET"]
with open(sys.argv[1], "w", encoding="utf-8") as f:
    f.write(json.dumps(data, separators=(",", ":")))
PY

gc secrets versions add "${SECRET_NAME}" --data-file="${tmp_dir}/keys.json" >/dev/null

printf '%s' "${new_secret}" > "${secret_file}"
chmod 600 "${secret_file}"

count="$(wc -c < "${tmp_dir}/keys.json" | tr -d ' ')"
echo "登録しました: ${SECRET_NAME}（kid=${KID}、JSON ${count} バイト）"
echo "家（home-camera）に設定する値:"
echo "  CLOUD_TOKEN_KID=${KID}"
echo "  CLOUD_TOKEN_SECRET は ${secret_file} の中身（改行なし）"
echo "家へ渡したら、そのファイルを削除してください: rm -f ${secret_file}"
echo "確認: gcloud secrets versions access latest --secret=${SECRET_NAME} | python3 -c 'import json,sys; print(list(json.load(sys.stdin)))'"
