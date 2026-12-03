# 認識の処理時間ベンチマーク（CPU 2 / 4）

Cloud Run の CPU 数を決めるため、CPU を制限した Docker で MediaPipe の
姿勢・手の認識を回し、1フレームあたりの処理時間を測った結果です。

## 結論

- 15 fps の1フレーム予算 **66.7 ms** に対し、**CPU 2** で平均 **32.3 ms**、
  p95 **34.8 ms**、予算超過（フレーム落ち）**0 / 300**。
- **CPU 4** でも平均 **31.8 ms**、p95 **33.4 ms** で、CPU 2 から改善しない。
  この処理は実質シングルコアで、CPU を増やしても速くならない。
- 初期配備は **2 vCPU / 2 GiB** を推奨する。実カメラで p95 が予算に近づいた
  場合だけ 4 vCPU に上げる。メモリは実測ピーク 364 MB で、2 GiB は余裕がある。
- ただし本測定は合成画像・静止画によるもので、**手のランドマーク段階と人物
  検出器の再実行を含まない**。実映像ではこれより重くなる可能性があるため、
  配備後に実環境で再測定する（「制約・未確認」）。

## 測定条件

| 項目 | 値 |
|---|---|
| 入力 | スクリプトが生成する人物図形（外部素材・実在人物なし） |
| 解像度 / 形式 | 640×480、JPEG 品質 85（約 31.6 KB/フレーム） |
| フレーム数 | 300（ウォームアップ 30 を除く） |
| 想定 fps | 15（1フレーム予算 66.7 ms） |
| モデル | `pose_landmarker_full.task`、`hand_landmarker.task`（`recognition/scripts/download_models.py` の SHA256 で固定） |
| 処理 | `MediaPipeDetector.detect`（JPEG デコード + Pose + Hands）→ `GestureEngine.update` |
| コンテナ | `python:3.12-slim`、MediaPipe 0.10.35、OpenCV 5.1.0、NumPy 2.5.5 |
| CPU / メモリ | `docker run --cpus 2` / `--cpus 4`、`--memory 2g` |
| CPU 制限の確認 | cgroup v2 `cpu.max` = `200000 100000`（2 CPU）/ `400000 100000`（4 CPU） |
| ホスト | Linux x86_64、14 論理 CPU（他のコンテナと共有） |
| 測定日時 | 2026-12-03（UTC） |

同じ条件で2回測定し、平均の差は 0.9 ms 以内だった。以下は2回目の値
（`scripts/measure/results/cpu2.json`、`cpu4.json`）。

## 結果

「フレーム落ち」は、1フレームの処理時間が 15 fps の予算 66.7 ms を超えた
フレーム数。処理時間は `detect + engine`（本番のワーカーと同じ範囲）。

| CPU | 平均 (ms) | p50 (ms) | p95 (ms) | 最大 (ms) | フレーム落ち | 実効 fps | 姿勢検出 | ピーク RSS |
|---|---|---|---|---|---|---|---|---|
| 2 | 32.3 | 31.9 | 34.8 | 51.0 | 0 / 300 (0%) | 31.0 | 300 / 300 | 364 MB |
| 4 | 31.8 | 31.7 | 33.4 | 36.4 | 0 / 300 (0%) | 31.5 | 300 / 300 | 364 MB |

- `detect` だけとの差は 0.1 ms 未満で、ジェスチャー判定のコストは小さい。
- モデル読み込みを含む起動は約 0.8 秒（CPU 2: 860 ms、CPU 4: 816 ms）。
  min 0 のコールドスタートにはこの時間が加算される。
- 手は 300 フレームすべてで検出されなかった（合成図形のため）。HandLandmarker
  のランドマーク段階は動いていない。

## 考察

- CPU 2 と 4 で処理時間がほぼ同じなのは、MediaPipe（TFLite）の推論が単一
  スレッド中心で、CPU 数を増やしても並列化されないため。Cloud Run の CPU を
  4 に増やす費用対効果は、この処理範囲では見込めない。
- 15 fps に対して平均で約2倍、p95 でも約1.9倍の余裕がある。CPU 2 で
  フレーム落ちは 0 だった。
- ピークメモリ 364 MB はモデル2つと推論バッファを含む。2 GiB は十分だが、
  1 GiB で足りるかは未測定（Cloud Run の最小メモリとスレッド数による）。

## 制約・未確認

- **合成画像**であり実在の人物ではない。姿勢は全フレームで検出できたが、
  MediaPipe の VIDEO モードのトラッキングが効いているため、**人物検出器の
  毎フレーム再実行は含まない**。動きが大きく追跡が切れる実映像では追加コスト
  がかかる。
- **手のランドマーク段階が未計測**。合成図形では手が検出されず、HandLandmarker
  は手の検出器までしか動いていない。手ジェスチャーを多用する実映像では、
  本結果より重くなる。本結果は下限寄りの値として扱う。
- 実 Cloud Run（割り当て CPU、CPU バースト、ネットワーク越しのフレーム入力）
  は未確認。ローカルの cgroup 制限と Cloud Run のスロットリングは同じでは
  ない。実カメラ接続後に p95 とフレーム落ちを再測定する。
- 静止した単一図形のため、フレーム間の変化や JPEG の多様性は限定的。
- 本番の `recognition/Dockerfile` は `libGLESv2.so.2` が無く MediaPipe を
  起動できない（別 issue）。本測定は計測用 Dockerfile で `libgles2` /
  `libegl1` を追加している。

## 再現手順

```bash
# 2 CPU と 4 CPU を続けて測定し、scripts/measure/results/cpu{2,4}.json を更新する
scripts/measure/run.sh

# フレーム数を変える場合
FRAMES=500 scripts/measure/run.sh
```

個別に実行する場合:

```bash
docker build -t remo-trace-recognition-bench:local \
  -f scripts/measure/Dockerfile .

docker run --rm --cpus 2 --memory 2g \
  --user "$(id -u):$(id -g)" \
  -v "$PWD/scripts/measure/results:/app/scripts/measure/results" \
  remo-trace-recognition-bench:local \
  python scripts/measure/benchmark_recognition.py \
    --cpus 2 --memory 2g --frames 300 \
    --output scripts/measure/results/cpu2.json
```

- 所要時間: 初回はイメージ作成とモデル取得で 3〜6 分、2回目以降は1分弱。
- 出力: `scripts/measure/results/cpu2.json` / `cpu4.json`（生データをコミット）。
- 測定用 Dockerfile は本番イメージを変更せず、MediaPipe に必要な GL ライブラリ
  だけ追加する。

## 著作権・肖像権

入力画像は `benchmark_recognition.py` が毎回生成する図形だけで、外部の画像・
映像は読み込まない。実在の人物・実データは含まず、画像ファイルもリポジトリに
置かない。
