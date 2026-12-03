#!/usr/bin/env bash
# 認識サービスの HMAC 鍵 (recognition-ingest-keys) を Secret Manager に登録する。
# Cloud Shell で実行する。値は画面に出さない（docs/DEPLOY.md §3.3、§6.7）。
#
# 使い方:
#   bash scripts/cloud/register-recognition-keys.sh [--kid k1] [--project remo-trace] [--add]
#   bash scripts/cloud/register-recognition-keys.sh --verify --kid k1 [--project remo-trace]
#
#   --kid      登録する kid。小文字英数字 1〜16 文字（既定 k1）
#   --project  GCP プロジェクト（既定は gcloud の現在の設定）
#   --add      既に鍵一覧がある場合に、kid を追記する（ローテーション）。
#              指定しない場合、一覧が既にあれば何もせず終了する
#   --verify   登録は行わず、手元の鍵ファイル（./recognition-token-secret-<kid>.txt）が、
#              最新の版の同じ kid の鍵と一致するかだけを確認する（秘密は表示しない）。
#              登録時と同じ --project を指定する
#
# 秘密の値（家の CLOUD_TOKEN_SECRET に設定する値）は、画面に出さず、
# 権限 600 のファイルに書く。家へ渡したら、そのファイルを削除する。
#
# 並行実行の条件（重要）:
#   Secret Manager には、版の追加に「読んだ版から変わっていないこと」を条件にする機能がない。
#   このスクリプトのロックは、同じ端末・同じ HOME の同時実行だけを防ぐ。次は、同じプロジェクトで
#   並行して行わない: 別の端末、別の Cloud Shell、別の HOME、手動の版の追加・更新、他のスクリプト。
#   登録直後の確認は、「その時点の最新の版」に今の鍵があるかを見るだけで、その後に別の登録が
#   古い一覧で上書きした場合は検出できない。複数の kid を続けて登録した後は、最後に、
#   それぞれの kid を --verify で、1回確認する。
# bash -x / set -x で起動されても、秘密をトレースに出さない
set +x
set -euo pipefail
umask 077

KID="k1"
PROJECT=""
ADD="false"
VERIFY="false"
SECRET_NAME="recognition-ingest-keys"

while [ $# -gt 0 ]; do
  case "$1" in
    --kid) KID="${2:-}"; shift 2 ;;
    --project) PROJECT="${2:-}"; shift 2 ;;
    --add) ADD="true"; shift ;;
    --verify) VERIFY="true"; shift ;;
    -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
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

# 手元の鍵ファイルと、最新の版の同じ kid の鍵を、秘密を表示せずに比較する。
# 終了コード: 0=一致、1=読み取れない、3=解析できて、鍵がない・違う、4=解析できない（確認不能）
verify_key() {
  local file="$1" latest_json local_secret
  if ! latest_json="$(gc secrets versions access latest --secret="${SECRET_NAME}" 2>/dev/null)"; then
    return 1
  fi
  if ! local_secret="$(cat "${file}" 2>/dev/null)"; then
    return 1
  fi
  LATEST_JSON="${latest_json}" NEW_KID="${KID}" LOCAL_SECRET="${local_secret}" python3 -c '
import json, os, sys
try:
    d = json.loads(os.environ["LATEST_JSON"])
except ValueError:
    sys.exit(4)
if not isinstance(d, dict):
    sys.exit(4)
sys.exit(0 if d.get(os.environ["NEW_KID"]) == os.environ["LOCAL_SECRET"] else 3)
' 2>/dev/null
}

if [ "${VERIFY}" = "true" ]; then
  verify_file="./recognition-token-secret-${KID}.txt"
  [ -f "${verify_file}" ] || { echo "${verify_file} がありません。" >&2; exit 1; }
  rc=0; verify_key "${verify_file}" || rc=$?
  case "${rc}" in
    0) echo "一致しました: 最新の版の kid=${KID} は、${verify_file} の鍵と同じです。"; exit 0 ;;
    1) echo "確認できません: 最新の版か鍵ファイルを読めませんでした。" >&2; exit 1 ;;
    4) echo "確認できません: 最新の版を JSON として解析できませんでした。ファイルは削除しないでください。" >&2; exit 1 ;;
    *) echo "不一致: 最新の版に kid=${KID} の同じ鍵がありません。別の登録と競合した可能性があります。" >&2; exit 3 ;;
  esac
fi

# 秘密の入れ物があるか確認する（terraform apply 前なら無い）
if ! gc secrets describe "${SECRET_NAME}" >/dev/null 2>&1; then
  echo "${SECRET_NAME} がありません。先に infra の terraform apply を実行してください。" >&2
  exit 1
fi

# 同じ端末での同時実行を防ぐ（読み取りから版の追加まで、1つずつ行う）。
# 別の端末・別の Cloud Shell からの同時実行は、このロックでは防げない。
# 鍵の登録は、1人・1か所で、1回ずつ実行する。登録後の確認（下）で、競合を検出する。
command -v flock >/dev/null || { echo "flock が見つかりません。中止します。" >&2; exit 1; }
lock_file="${HOME}/.remo-trace-register-recognition-keys.lock"
exec 9>"${lock_file}"
if ! flock -n 9; then
  echo "別の登録が実行中です。終わってから、もう一度実行してください。何も変更していません。" >&2
  exit 1
fi

# 既存の版（有効なもの）があるか。取得の失敗と「版なし」を区別する
if ! versions_out="$(gc secrets versions list "${SECRET_NAME}" --filter="state=ENABLED" --limit=1 --format="value(name)" 2>/dev/null)"; then
  echo "${SECRET_NAME} の版の一覧を取得できませんでした。権限と通信を確認してください。何も変更していません。" >&2
  exit 1
fi
existing=""
if [ -n "${versions_out}" ]; then
  # 版がある: 読めて、JSON のオブジェクトであることを確認できたときだけ続ける
  if ! existing="$(gc secrets versions access latest --secret="${SECRET_NAME}" 2>/dev/null)"; then
    echo "${SECRET_NAME} の最新の版を読めませんでした。何も変更していません。" >&2
    exit 1
  fi
  if ! printf '%s' "${existing}" | python3 -c 'import json,sys; sys.exit(0 if isinstance(json.load(sys.stdin), dict) else 1)' 2>/dev/null; then
    echo "${SECRET_NAME} の最新の版が、JSON のオブジェクトではありません。何も変更していません。" >&2
    exit 1
  fi
fi

if [ -n "${existing}" ] && [ "${ADD}" != "true" ]; then
  echo "${SECRET_NAME} には既に鍵一覧があります。何も変更していません。" >&2
  echo "kid を追記する場合は --add を付けてください（既存の kid は変わりません）。" >&2
  exit 3
fi

secret_file="./recognition-token-secret-${KID}.txt"
if [ -e "${secret_file}" ]; then
  echo "${secret_file} が既にあります。上書きしません。中身を確認して、削除または移動してください。" >&2
  exit 1
fi
tmp_dir="$(mktemp -d)"
registered="false"
created_file="false"
cleanup() {
  rm -rf "${tmp_dir}"
  # 版を追加できなかったときは、自分が作った鍵ファイルだけを削除する（他の実行のファイルは消さない）
  if [ "${registered}" != "true" ] && [ "${created_file}" = "true" ]; then rm -f "${secret_file}"; fi
}
trap cleanup EXIT
new_secret="$(openssl rand -hex 32)"
# 版を追加する前に、鍵ファイルを新規・権限 600 で確保して書く（既存は上書きしない）
( set -C; : > "${secret_file}" ) 2>/dev/null || { echo "${secret_file} を作成できません。何も変更していません。" >&2; exit 1; }
created_file="true"
chmod 600 "${secret_file}"
printf '%s' "${new_secret}" > "${secret_file}"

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
registered="true"

# 登録後の確認: 最新の版に、今の kid と秘密が入っているか（秘密は表示しない）。
# 読み取れない・解析できない場合は「確認不能」として、鍵ファイルを保持する。
verify_hint="bash scripts/cloud/register-recognition-keys.sh --verify --kid ${KID}${PROJECT:+ --project ${PROJECT}}"
rc=0; verify_key "${secret_file}" || rc=$?
case "${rc}" in
  0) ;;
  1|4)
    echo "登録は成功しましたが、直後の確認ができていません（最新の版を読めない、または解析できない）。" >&2
    echo "${secret_file} は削除せず、保持してください。あとで、次を実行して確認してください:" >&2
    echo "  ${verify_hint}" >&2
    exit 1 ;;
  *)
    echo "警告: 登録後の最新の版に、kid=${KID} の同じ鍵がありません。別の登録と競合した可能性があります。" >&2
    echo "${secret_file} の鍵は使わないでください。削除し、別の kid で、もう一度実行してください。" >&2
    exit 1 ;;
esac

count="$(wc -c < "${tmp_dir}/keys.json" | tr -d ' ')"
echo "登録しました: ${SECRET_NAME}（kid=${KID}、JSON ${count} バイト）"
echo "家（home-camera）に設定する値:"
echo "  CLOUD_TOKEN_KID=${KID}"
echo "  CLOUD_TOKEN_SECRET は ${secret_file} の中身（改行なし）"
echo "家へ渡したら、そのファイルを削除してください: rm -f ${secret_file}"
echo "あとで確認する場合（秘密は表示しない）: ${verify_hint}"
