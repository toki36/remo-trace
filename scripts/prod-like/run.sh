#!/usr/bin/env bash
# 本番相当（認証あり・ダミー秘密）の compose を起動して、認証経路を確認する。
#
#   scripts/prod-like/run.sh
#
# 終了コード: 0=すべて成功 / 1=失敗（どの確認が失敗したかを stderr に出す）。
# 実クラウド・実秘密は使わない。既存の開発用 compose を消さないよう、
# 試験専用の project 名（remo-trace-prodlike[-suffix]）だけを使う。
set -euo pipefail

cd "$(dirname "$0")/../.."

# COMPOSE_PROJECT_NAME は受け付けない（既存の開発用 project を誤って消さないため）。
# 実行ごとに一意な project 名を使い、前回の残りや他の実行を down しない。
# 並列に動かすときは PROD_LIKE_PROJECT_SUFFIX に英小文字と数字を指定する。
suffix="${PROD_LIKE_PROJECT_SUFFIX:-}"
if [ -n "${suffix}" ] && ! [[ "${suffix}" =~ ^[a-z0-9]+$ ]]; then
  echo "NG: PROD_LIKE_PROJECT_SUFFIX は英小文字と数字だけにしてください: ${suffix}" >&2
  exit 1
fi
run_id="$(date -u +%Y%m%d%H%M%S)-$$"
project="remo-trace-prodlike-${run_id}"
if [ -n "${suffix}" ]; then
  project="${project}-${suffix}"
fi
# 同じ名前が既にある場合は、他の実行（または残り）を消さないように中止する。
if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=${project}")" ] \
  || [ -n "$(docker volume ls -q --filter "label=com.docker.compose.project=${project}")" ]; then
  echo "NG: project ${project} が既にあります。別の実行と衝突したため中止します。" >&2
  exit 1
fi
# CI などの後片付けが、この実行で作った project だけを対象にできるようにする。
printf '%s\n' "${project}" > prod-like-project.txt
export FRONT_PORT="${FRONT_PORT:-35173}"
export BACKEND_PORT="${BACKEND_PORT:-38080}"
export MOCK_IR_PORT="${MOCK_IR_PORT:-38081}"
failure_log="${PROD_LIKE_FAILURE_LOG:-prod-like-failure.log}"

compose() {
  docker compose -p "${project}" -f docker-compose.yml -f docker-compose.prod-like.yml "$@"
}

cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
}

on_exit() {
  local status=$?
  if [ "${status}" -ne 0 ]; then
    # 片付けの前に、失敗時のログを残す（CI のログにも出す）。
    echo "失敗したため、コンテナのログを ${failure_log} に出します" >&2
    compose logs --no-color >"${failure_log}" 2>&1 || true
    tail -n 200 "${failure_log}" >&2 || true
  fi
  cleanup
  exit "${status}"
}
trap on_exit EXIT

echo "起動: project=${project} front=${FRONT_PORT} backend=${BACKEND_PORT}"
compose up -d --build

python3 scripts/prod-like/check.py \
  --front "http://127.0.0.1:${FRONT_PORT}" \
  --backend "http://127.0.0.1:${BACKEND_PORT}"
