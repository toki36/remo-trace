#!/usr/bin/env bash
# 本番相当（認証あり・ダミー秘密）の compose を起動して、認証経路を確認する。
#
#   scripts/prod-like/run.sh
#
# 終了コード: 0=すべて成功 / 1=失敗（どの確認が失敗したかを stderr に出す）。
# 実クラウド・実秘密は使わない。検証後は自分が起動した compose だけを down する。
set -euo pipefail

cd "$(dirname "$0")/../.."

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-remo-trace-prodlike}"
export FRONT_PORT="${FRONT_PORT:-35173}"
export BACKEND_PORT="${BACKEND_PORT:-38080}"
export MOCK_IR_PORT="${MOCK_IR_PORT:-38081}"

compose() {
  docker compose -f docker-compose.yml -f docker-compose.prod-like.yml "$@"
}

cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "起動: project=${COMPOSE_PROJECT_NAME} front=${FRONT_PORT} backend=${BACKEND_PORT}"
compose up -d --build

python3 scripts/prod-like/check.py \
  --front "http://127.0.0.1:${FRONT_PORT}" \
  --backend "http://127.0.0.1:${BACKEND_PORT}"
