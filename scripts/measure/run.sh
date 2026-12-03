#!/usr/bin/env bash
# CPU 2/4 を制限したコンテナで認識の処理時間を測り、JSON を results/ に残す。
#
# 使い方:
#   scripts/measure/run.sh
#   FRAMES=500 scripts/measure/run.sh
#
# 所要時間の目安: イメージ作成 3〜6分（初回はモデル取得を含む）、測定 1分弱。
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
image="${IMAGE:-remo-trace-recognition-bench:local}"
frames="${FRAMES:-300}"
memory="${MEMORY:-2g}"
results="$root/scripts/measure/results"

mkdir -p "$results"

docker build --tag "$image" --file "$root/scripts/measure/Dockerfile" "$root"

for cpus in 2 4; do
  echo "== ${cpus} CPUs (${memory}) =="
  docker run --rm \
    --cpus "$cpus" \
    --memory "$memory" \
    --user "$(id -u):$(id -g)" \
    --volume "$results:/app/scripts/measure/results" \
    "$image" \
    python scripts/measure/benchmark_recognition.py \
      --cpus "$cpus" \
      --memory "$memory" \
      --frames "$frames" \
      --output "scripts/measure/results/cpu${cpus}.json"
done

echo "結果: $results/cpu2.json, $results/cpu4.json"
