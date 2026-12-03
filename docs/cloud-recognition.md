# 認識のクラウド化（設計）

MediaPipe（Pose + Hands）の認識を Cloud Run で動かすための設計。実装前に合意するための文書で、コード・Terraform・workflow は含まない。

- 関連: [cloud-architecture.md](./cloud-architecture.md)（v2 の全体構成）、[DEPLOY.md](./DEPLOY.md)（配備手順）、手順書の「認識のクラウド化」。
- 前提: 家のカメラ（ESP32 の MJPEG）はクラウドから直接届かない。家の**カメラ中継**が取り込み、間引いた JPEG を送る。映像は保存しない。
- この文書の「事実」は 2026-12-03 時点のコード・公開ドキュメントで確認したもの。「推測」「未確認」はその都度明記する。

## 1. 構成

```mermaid
flowchart LR
  subgraph Home["家（LAN）"]
    cam["ESP32 カメラ<br/>MJPEG"]
    relay["カメラ中継<br/>（新規 home-camera）"]
  end

  subgraph Cloud["Google Cloud（asia-northeast1 案）"]
    rec["Cloud Run: remo-trace-recognition<br/>WebSocket /ws/frames"]
    backend["Cloud Run: backend<br/>Go API"]
    front["Cloud Run: front<br/>React Router"]
    sql[("Cloud SQL<br/>PostgreSQL 16")]
    sm["Secret Manager"]
  end

  cam -->|LAN HTTP MJPEG| relay
  relay -->|WSS /ws/frames<br/>JPEG + HMAC トークン| rec
  rec -->|HTTPS /internal/detections<br/>X-API-Key| backend
  backend --> sql
  front -->|/api/* 中継| backend
  rec -->|秘密の取得| sm
```

| コンポーネント | 役割 | 状態 |
|---|---|---|
| ESP32 カメラ | MJPEG を配信（既存） | 事実（`micon/`） |
| カメラ中継（新規 `home-camera/`） | カメラの MJPEG を取り込み、fps・解像度を落として JPEG をクラウドへ送る。再接続する | 未実装（#3） |
| `remo-trace-recognition`（新規 Cloud Run） | WebSocket でフレームを受け取り、MediaPipe で認識し、検出だけを backend へ送る | 未実装（#2・#6） |
| backend | `/internal/detections` で受け取り、既存どおり操作・ログ | 事実（v2） |
| front / DB | 変更なし | 事実 |

- クラウドから家へは接続しない（家 → クラウドの外向きのみ）。
- 1 セッション = 1 WebSocket 接続。同時接続は 1（Cloud Run の max instances 1・concurrency 1 と、アプリ側の 1 接続ガードで担保）。
- 現在の recognition は「家のカメラを自分で読む」実装（`recognition/src/gesture_recognition/stream/`）。クラウド版は入力だけを WebSocket に差し替え、認識・送信のロジックは共通にする（#2）。

## 2. データの流れと見積もり

### 2.1 前提

| 項目 | 値 | 根拠 |
|---|---|---|
| 入力解像度 | 640×480（案） | ESP32 カメラの MJPEG は 640×480 を想定。実機の解像度は未確認 |
| 送信 fps | **15 fps（現行と同じ）** | 現行の手本・`TARGET_FPS=15`・`WINDOW_FRAMES=30`・stride 3 に合わせる。5 fps に落とすと窓が 2 秒でなく 6 秒になり、手本との一致・初回判定が崩れる（`temporal_engine`）。fps を下げる案は #4 で精度を測ってから |
| JPEG 品質 | 70（案） | 現行 Webcam プロファイルは 80（`stream/profile.py`）。70 で 1 フレームあたりのサイズを抑える |
| 1 フレームの JPEG サイズ | 20〜40 KB | **推測**（シーン依存。実測は #4 の測定で確認） |
| 1 セッションの長さ | 最大 30 分（案） | Cloud Run の WebSocket はリクエストタイムアウトまで（最大 60 分）。60 分を上限に、アプリ側で 30 分で区切って再接続させる |
| 映像の保存 | しない | 方針（手順書）。フレームはメモリ上だけで処理する |

### 2.2 帯域

1 フレーム 30 KB・15 fps のとき:

- 30 KB × 15 = 450 KB/s ≒ **3.6 Mbps**
- 1 セッション 30 分で 450 KB/s × 1,800 s ≒ **810 MB**

JPEG サイズが 40 KB なら 4.8 Mbps・30 分で約 1,080 MB、20 KB なら 2.4 Mbps・約 540 MB。15 fps を保つため、帯域は解像度・JPEG 品質で調整する（640×480・q70 を案に、実測は #4）。**フレームサイズは推測**なので、実測で置き換える。

なお、5 fps に間引く案を採る場合は、`TARGET_FPS`・`WINDOW_FRAMES`・`INFERENCE_STRIDE_FRAMES` を 5 fps 用に変え、15 fps で集めた手本との精度を #4 で測り直す必要がある（この設計の初期案では 15 fps を維持する）。

### 2.3 遅延（目安）

| 区間 | 目安 | 区分 |
|---|---|---|
| カメラ → 中継（LAN） | 10〜50 ms | 推測 |
| 中継 → Cloud Run（東京） | 20〜60 ms（RTT） | 推測。回線次第 |
| フレーム待ち（15 fps） | 平均 33 ms・最大 66 ms | 計算 |
| 認識（1 フレーム） | 50〜200 ms | **未確認**（#4 で測定。CPU 2 vCPU の想定）。上限の 200 ms では 15 fps の間隔 66 ms に追いつかないため、実測で 66 ms 未満を目標にする |
| 窓が埋まるまで | 約 2.0 秒 | 30 フレーム ÷ 15 fps（`TARGET_FPS`・`WINDOW_FRAMES`） |
| 確認（`CONFIRMATION_COUNT=2`） | 0.5〜1.0 秒 | 2 回続けて検出するまでの目安（推測） |
| 検出 → backend | 20〜50 ms | 推測（同一リージョン） |
| 合計（最初の検出まで） | 2.6〜3.3 秒 | 上記の合計（窓と確認を含む）。2 回目以降は 0.3〜0.8 秒。p95 は #4 で測る |

目標（案）: 2 vCPU で 15 fps を処理でき、2 回目以降の検出 p95 が 1 秒以内。最初の検出は窓と確認の分だけ遅くなる（上のとおり 2.6〜3.3 秒）。達成できなければ 4 vCPU か解像度・品質を下げる（#4 の結果で決める）。

### 2.4 フレーム落とし

- 中継: 前のフレームを送信中のときは新しいフレームを 1 枚だけ保持し、送信が終わったら最新を送る（キューを溜めない）。
- 認識: 受信が処理より速いときは、読めている最新フレームだけを処理する（古いフレームを捨てる）。`recognition_reset_gap_seconds`（既定 1.5 秒）を超える空白があれば時系列ウィンドウをリセットする（現行実装と同じ）。
- これにより、遅い回線・遅い CPU でも遅延が蓄積しない。

## 3. 認証

### 3.1 カメラ中継 → 認識

- Cloud Run は**公開**（`--allow-unauthenticated`）にする。家の PC にサービスアカウント鍵を置かずに済むため。守りはアプリ層のトークンで行う。
- 共有秘密 `recognition-ingest-secret` を Secret Manager に置く（値は軍曹が入れる）。
- トークン: `exp`（Unix 秒）と `HMAC-SHA256(secret, exp)` を連結したもの。`Authorization: Bearer <exp>.<hex>` で送る。
  - 有効期限は **5 分**。中継は期限の 1 分前に更新する。サーバーは ±60 秒の時計ずれを許す。
  - 使い回し（リプレイ）は、短い期限と「同時 1 接続」で実質的に防ぐ。厳密なワンタイム性は持たない（必要なら nonce を追加）。
- 接続は 1 本だけ許可する。2 本目は 429 で拒否し、中継はバックオフして再試行する。

### 3.2 認識 → backend

- 既存の `INTERNAL_API_KEY` を `X-API-Key` で送る（v2 と同じ）。認識サービスに Secret Manager から渡す。
- backend の URL は環境変数（`BACKEND_URL`）。同一リージョンの Cloud Run 間。

### 3.3 失敗時

| 状況 | 動作 |
|---|---|
| トークン期限切れ・401 | 中継がトークンを作り直して再接続 |
| 429（同時接続） | 指数バックオフ（例: 1 秒 → 最大 30 秒）で再試行 |
| WebSocket が 60 分で切れる | サーバーは 30 分で正常終了し、中継が新しいトークンで再接続 |
| 認識の 1 フレームがタイムアウト | そのフレームを捨て、次のフレームへ。連続して失敗する場合はセッションを切り、中継が再接続 |
| backend が 5xx / 停止中 | 検出の送信を既存の再試行（3 回）で行い、失敗はログに残す。セッションは維持 |

## 4. 費用の概算

### 4.1 単価（2026-12-03 に公式ページを取得）

Cloud Run の WebSocket は「接続が開いている間はインスタンスが active」とみなされ、**インスタンス課金**になる（[Cloud Run の WebSocket](https://cloud.google.com/run/docs/triggering/websockets)、[Cloud Run の料金](https://cloud.google.com/run/pricing)）。

| 資源 | 単価 | 出典 |
|---|---|---|
| CPU（インスタンス課金） | $0.000018/vCPU 秒 | https://cloud.google.com/run/pricing |
| メモリ（インスタンス課金） | $0.000002/GiB 秒 | 同上 |
| 無料枠（インスタンス課金） | 240,000 vCPU 秒・450,000 GiB 秒/月 | 同上 |

### 4.2 1 時間あたり

- **2 vCPU / 4 GiB**: CPU $0.000018 × 2 × 3,600 = $0.1296、メモリ $0.000002 × 4 × 3,600 = $0.0288。合計 **約 $0.16/時**。
- **4 vCPU / 4 GiB**: CPU $0.2592 + メモリ $0.0288 = **約 $0.29/時**。
- 無料枠は 2 vCPU なら CPU で 120,000 秒（約 33 時間）、メモリで 112,500 秒（約 31 時間）。**月 31 時間までは無料枠内**（他の Cloud Run 利用と合算）。
- 1 日 2 時間 × 30 日 = 60 時間の利用なら、2 vCPU で 60 − 31 = 29 時間 × $0.16 ≒ **$4.6/月**（無料枠を認識だけで使い切る前提の概算）。
- 1 日 1 時間（30 時間）なら無料枠内で **$0**（他サービスの利用が無い場合）。

### 4.3 注意

- 無料枠は同じ請求アカウント内の Cloud Run 全体で合算される。front / backend の利用分だけ差し引かれる。
- 接続が開いている限り課金される。中継を止め忘れると、その分だけ課金が続く。
- 通信: 家 → 認識のアップロード（ingress）は通常課金されない。認識 → backend の同一リージョン通信と、front の応答（egress）は**未確認**（デモ規模では小さい見込み）。
- 東京リージョンの実単価、無料枠の適用は Pricing Calculator で確認する（**未確認**）。

## 5. 停止

| 方法 | 内容 |
|---|---|
| 接続が無いとき | min instances 0。WebSocket が閉じ、アイドルになれば 0 台に縮む（課金停止） |
| セッション時間制限 | 30 分でサーバーから閉じる。中継は再接続するため、止めたいときは中継も止める |
| 夜間の自動停止 | 既存の `deploy-stop` に認識サービスを追加し、min 0 にする（#6）。DB も同時に止める |
| 手動 stop | 中継を止め、`gcloud run services update remo-trace-recognition --min-instances=0`。即時に 0 台へ落とすなら `--scaling=0`（Cloud Run の手動スケーリング）を使う。完全に止めるならサービス削除（deploy で再作成） |
| 注意 | WebSocket が開いていると min 0 でもインスタンスは残る。**止めるときは中継も止める**。 |

## 6. 測定計画（#4）

| 項目 | 方法 | 合格の目安（案） |
|---|---|---|
| 1 フレームの認識時間 | CPU を `--cpus 2` / `--cpus 4` に制限した Docker で、同じクリップを流して計測 | 2 vCPU で平均 **66 ms 未満**（15 fps のフレーム間隔に追いつく）。超える場合は 4 vCPU か fps を下げて手本を取り直す |
| 同時処理 | 15 fps の到着に対して処理が追いつくか（キューが溜まらないか） | 取りこぼしが 5% 未満 |
| 検出までの遅延 | フレーム受信 → 検出送信の時刻差（p50 / p95） | p95 1 秒以内 |
| メモリ | 4 GiB で足りるか（OOM しないか） | OOM なし |
| 帯域 | 640×480・q70・15 fps の JPEG サイズを実測 | 1 フレーム 40 KB 以下（15 fps で 4.8 Mbps 以下） |
| コールドスタート | 0 台から接続したときの起動時間 | 中継の再試行で吸収できる範囲（目安 30 秒以内） |

- サンプル映像は著作権・人物の権利に注意し、公開リポジトリに実データを置かない（生成した映像か、利用許諾のある短いクリップを手元で使う）。
- 測定スクリプトと結果は `docs/` に置く（#4）。結果が目標に届かない場合は、fps・解像度・CPU を調整する。

## 7. 実装との差分（この設計で決めること）

| 項目 | 現状 | この設計 |
|---|---|---|
| 入力 | 家の MJPEG / Webcam を recognition が直接読む | 家の中継が WebSocket で JPEG を送る（#2・#3） |
| 実行場所 | 家の PC | Cloud Run `remo-trace-recognition`（#6） |
| 認証（入力） | カメラの API キー（`CAMERA_API_KEY`） | `recognition-ingest-secret` の HMAC トークン（5 分） |
| 送信先 | `GO_API_URL` + `GO_API_KEY`（backend） | 変えない（`GO_API_URL` + `GO_API_KEY` のまま。backend の URL と鍵） |
| スケール | 常駐 | min 0・max 1・concurrency 1、30 分セッション |
| 停止 | プロセスを止める | 中継停止 + min 0（またはサービス削除） |

- 既存の認識ロジック（MediaPipe のモデル・window・stride・クールダウン）は変えない。入力アダプタだけを追加する。
- 実装 issue: #2（WebSocket 入力）、#3（カメラ中継）、#4（測定）、#5（compose 通し）、#6（Terraform / workflow）、#7（DEPLOY 追記）。

## 8. 未確認・リスク

- 実機のカメラ解像度・MJPEG の実 fps、実回線での帯域と遅延。
- MediaPipe の 1 フレーム処理時間（CPU・メモリをいくつ積めば 15 fps を安定して出せるか）。#4 で測る。
- Cloud Run の WebSocket とインスタンス課金の実請求（公式ドキュメントの記載どおりか）。
- 東京リージョンの単価、無料枠の適用、egress の費用。
- 家の PC の時計ずれ（トークンの有効期限に影響）。NTP 同期を前提にする。
- 同時接続 1 のため、2 台目のカメラや複数人での利用はできない（必要になったら別サービス・別接続に分ける）。
- 映像を保存しないため、誤検出の原因調査はログ（検出イベント）だけになる。
