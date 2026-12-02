#!/usr/bin/env bash
# 本番相当（認証あり・ダミー秘密）の compose を起動して、認証経路を確認する。
#
#   scripts/prod-like/run.sh
#
# 終了コード: 0=すべて成功 / 1=失敗（どの確認が失敗したかを stderr に出す）。
# 実クラウド・実秘密は使わない。既存の開発用 compose を消さないよう、
# 専用の COMPOSE_PROJECT_NAME で起動し、その project だけを down する。
set -euo pipefail

cd "$(dirname "$0")/../.."

project="${COMPOSE_PROJECT_NAME:-remo-trace-prodlike}"
if [ "${project}" = "remo-trace" ]; then
  echo "NG: COMPOSE_PROJECT_NAME=remo-trace は既存の開発用 compose と同じ名前です。" >&2
  echo "    別の名前（既定の remo-trace-prodlike など）を指定してください。" >&2
  exit 1
fi
export COMPOSE_PROJECT_NAME="${project}"
export FRONT_PORT="${FRONT_PORT:-35173}"
export BACKEND_PORT="${BACKEND_PORT:-38080}"
export MOCK_IR_PORT="${MOCK_IR_PORT:-38081}"
failure_log="${PROD_LIKE_FAILURE_LOG:-prod-like-failure.log}"

compose() {
  docker compose -f docker-compose.yml -f docker-compose.prod-like.yml "$@"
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

echo "起動: project=${COMPOSE_PROJECT_NAME} front=${FRONT_PORT} backend=${BACKEND_PORT}"
compose up -d --build

python3 scripts/prod-like/check.py \
  --front "http://127.0.0.1:${FRONT_PORT}" \
  --backend "http://127.0.0.1:${BACKEND_PORT}"
