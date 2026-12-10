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
  relay -->|WSS /ws/frames<br/>JPEG + Bearer v1 トークン| rec
  rec -->|HTTPS /internal/detections<br/>X-API-Key| backend
  backend --> sql
  front -->|/api/* 中継| backend
  rec -->|秘密の取得| sm
```

| コンポーネント | 役割 | 状態 |
|---|---|---|
| ESP32 カメラ | MJPEG を配信（既存） | 事実（`micon/`） |
| カメラ中継（`home-camera/`） | カメラの MJPEG を取り込み、fps・解像度を落として JPEG をクラウドへ送る。キュー・帯域適応・再接続・自己診断（#205） | 実装済み（#190）。会場の実測は未確認 |
| `remo-trace-recognition`（Cloud Run） | WebSocket でフレームを受け取り、MediaPipe で認識し、検出だけを backend へ送る | 実装済み（#196/#193）。実機・実測は未確認 |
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
| 1 セッションの長さ | 最大 30 分 | サーバーが 30 分で正常終了（コード 1000）し、中継が新しいトークンで再接続する（#211）。Cloud Run のタイムアウト（既定 3600 秒＝60 分。Terraform の `recognition_timeout_seconds` と GitHub の `RECOGNITION_TIMEOUT_SECONDS` で 1〜3600 秒に設定でき、Deploy app も同じ値で上書きする）が既定のままなら、アプリの 30 分が先に来る。1800 秒より短く設定した場合は、Cloud Run 側が先に接続を切り得る（中継は再接続する） |
| 無通信の上限 | 10 秒 | フレームが来なければ 4408 で閉じる（#211） |
| 1 フレームの上限 | 300 KB・1280×960・20 fps | 300 KB または 1280×960 を超えると 4413。20 fps 超過はそのフレームを捨てて接続は維持。ライブラリ上限（600 KB）を超えると 1009（#211。値は測定後に調整） |
| 映像の保存 | しない | 方針（手順書）。フレームはメモリ上だけで処理する |

### 2.2 帯域

1 フレーム 30 KB・15 fps のとき:

- 30 KB × 15 = 450 KB/s ≒ **3.6 Mbps**
- 1 セッション 30 分（実装済み）で 450 KB/s × 1,800 s ≒ **810 MB**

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

- 中継（`home-camera`）: 送信キューは既定 1 枚。送信が遅いと**古いフレームを捨てて最新だけ**を送る（遅延を溜めない）。キュー破棄が続く、または1回の送信が現在のフレーム間隔を超えると、`MIN_FPS` まで自動で fps を半減し、速くなると 1 fps ずつ戻す。
- 認識: 受信が処理より速いときは、読めている最新フレームだけを処理する（古いフレームを捨てる）。`recognition_reset_gap_seconds`（既定 1.5 秒）を超える空白があれば時系列ウィンドウをリセットする（現行実装と同じ）。
- これにより、遅い回線・遅い CPU でも遅延が蓄積しない。

### 2.5 会場（展示）の回線前提

- 会場は**有線 LAN なし・会場 Wi-Fi のみ**。PC-A が会場 Wi-Fi に接続し、ESP32 の独自ネットワーク（カメラ・赤外線）へ届くようにする。家電操作は Tuya クラウド経由。
- ルーターの WAN にだけつなぐ（ICS で共有する）と NAT の内側になり、PC-A からカメラへ届かない。次のどちらかにする（設計は [exhibition-network.md](./exhibition-network.md) §3〜§4、手順は [HOME-RUNTIME.md](./HOME-RUNTIME.md) §1.1）。
  - 案1: ルーターを **AP モード・DHCP 無効**にし、ICS で `192.168.137.x` を配る。
  - 案2: **USB アダプター2枚**。WAN 側は ICS（`192.168.137.1/24`）、LAN 側は固定 IP（例 `192.168.10.250/24`）でゲートウェイ・DNS は空欄。
- 回線の帯域・遅延は会場でしか分からない。**展示前日と当日**に `home-camera --self-test --duration 20` で上り帯域と RTT を測る。同時 1 接続のため、実行前に `home-camera` を止める。RTT が測れない場合は推奨を出さない。
- 自己診断の推奨（30 KB/フレーム、約25%の余裕を見た目安）:
  - 4.8 Mbps 以上: 15 fps・640×480・品質 70
  - 2.4〜4.8: 10 fps・640×480・品質 60（15 fps の窓が崩れるため精度は要確認）
  - 1.2〜2.4: 8 fps・480×360・品質 60
  - 0.6〜1.2: 5 fps・320×240・品質 50
  - 0.6 未満: 2 fps・320×240・品質 40。**クラウド認識は使わず、PC-B のローカル認識へ切り替える**
- 中継は遅い回線に合わせて自動で fps を下げるが、**15 fps 未満では認識の窓（30 フレーム）が 2 秒でなくなる**。手本・精度への影響は #4 の測定まで未確認。会場では 15 fps を目標にし、足りなければローカル認識を選ぶ。

## 3. 認証

### 3.1 カメラ中継 → 認識

- Cloud Run は**公開**（`--allow-unauthenticated`）にする。家の PC にサービスアカウント鍵を置かずに済むため。守りはアプリ層の HMAC トークンで行う。
- 有効な kid の一覧 `{kid: secret}` を Secret Manager `recognition-ingest-keys` に置き、認識サービスには**ファイル**としてマウントする（環境変数 `RECOGNITION_INGEST_KEYS_FILE` を優先し、旧名 `WS_KEYS_FILE` も許容。例 `/etc/recognition-keys/keys.json`）。値は軍曹が入れる。
- 中継は、環境変数 `CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET` から **5 分期限のトークン**を作る。

  ```text
  Authorization: Bearer v1.<kid>.<exp>.<sig>
  sig = hex(HMAC-SHA256(secret[kid], "v1.<kid>.<exp>"))
  ```

  - `kid` は `[a-z0-9]{1,16}`。`exp` は Unix 秒。
  - 有効期限が残り 60 秒を超えていれば、再接続時も同じトークンを再利用する。60 秒以下なら作り直す。
  - サーバーは `exp < now - 60` と `exp > now + 360` を拒否する（時計ずれ ±60 秒を許容）。
- 認識は鍵一覧を**接続のたびと 60 秒ごと**にファイルから読み直す。更新後の一覧に kid が無い（または一覧が読めない）場合、既存の接続は次の確認時点で 4401 になる。マウントの反映遅延は未計測。ファイルが無い・壊れている・kid が不正なら **fail closed**（新しい接続を拒否）。
- 鍵の切り替えは kid を追加 → 中継を切り替え → 旧 kid を削除、の順で止めずに行える（`docs/DEPLOY.md` §6.7）。
- 旧 `X-API-Key` は、**`RECOGNITION_ALLOW_LEGACY_KEY=true` かつ非公開（`RECOGNITION_ALLOW_UNAUTHENTICATED=false`）の移行中だけ**、`WS_API_KEY` と一致する場合に受理する。既定 `false` では旧鍵を拒否し、deploy-app は `false` のとき `WS_API_KEY` を外す。旧鍵と公開の併用は workflow がエラーにする。
- 接続は 1 本だけ許可する。2 本目は 429 で拒否し、中継はバックオフして再試行する。

### 3.2 認識 → backend

- 既存の `INTERNAL_API_KEY` を `X-API-Key` で送る（v2 と同じ）。認識サービスに Secret Manager から渡す。
- backend の URL は環境変数（`BACKEND_URL`）。同一リージョンの Cloud Run 間。

### 3.3 失敗時

| 状況 | 動作 |
|---|---|
| トークン不正・期限切れ・kid 不明（401） | `CLOUD_TOKEN_KID` が `recognition-ingest-keys` にあり、`CLOUD_TOKEN_SECRET` が一致するか。PC-A の時計（±60 秒）も確認する |
| 旧 `X-API-Key` が 401 | 公開中・既定（`RECOGNITION_ALLOW_LEGACY_KEY=false`）では旧鍵を拒否する。移行は非公開・フラグ true・`WS_API_KEY` 一致のときだけ |
| 429（同時接続） | 指数バックオフ（例: 1 秒 → 最大 30 秒）で再試行 |
| セッション 30 分 | サーバーがコード 1000 で正常終了する。中継が新しい 5 分トークンを作って再接続する（#211） |
| 無通信 10 秒 | サーバーが 4408 で閉じる。カメラ・中継の停止、fps を確認する |
| フレームが大きい・寸法超過 | 4413 で拒否。中継の解像度・JPEG 品質を下げる（上限 300 KB・1280×960） |
| レート超過（20 fps 超） | そのフレームを捨て、接続は維持する。中継の fps を下げる |
| ライブラリ上限（600 KB）超 | 1009 で接続が閉じる。フレームサイズを下げる |
| 接続中に kid を失効 | 60 秒ごとの再確認で 4401。新しい kid で中継を再起動する |
| 認識の 1 フレームがタイムアウト | そのフレームを捨て、次のフレームへ。連続して失敗する場合はセッションを切り、中継が再接続 |
| backend が 5xx / 停止中 | 検出の送信を既存の再試行（3 回）で行い、失敗はログに残す。セッションは維持 |
| 会場 Wi-Fi が切れる | 中継は指数バックオフで再接続し、切断中のフレームは捨てる。プロセスは落とさない |
| 会場 Wi-Fi が遅い | 送信キューは最新1枚、古いフレームを捨て、fps を自動で下げる。15 fps を保てない場合は PC-B のローカル認識へ切り替える |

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
| セッション時間制限 | サーバーが 30 分で正常終了（1000）し、中継は再接続する。止めたいときは中継も止める（#211） |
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
| 認証（入力） | カメラの API キー（`CAMERA_API_KEY`） | kid と秘密から 5 分の HMAC トークン（`Authorization: Bearer v1.<kid>.<exp>.<sig>`）を作り、`recognition-ingest-keys` の kid で検証する |
| 送信先 | `GO_API_URL` + `GO_API_KEY`（backend） | 変えない（`GO_API_URL` + `GO_API_KEY` のまま。backend の URL と鍵） |
| スケール | 常駐 | min 0・max 1・concurrency 1。セッションは 30 分で正常終了し、中継が再接続（実装済み） |
| 停止 | プロセスを止める | 中継停止 + min 0（またはサービス削除） |

- 既存の認識ロジック（MediaPipe のモデル・window・stride・クールダウン）は変えない。入力アダプタだけを追加する。
- 実装 issue: #2（WebSocket 入力）、#3（カメラ中継）、#4（測定）、#5（compose 通し）、#6（Terraform / workflow）、#7（DEPLOY 追記）。

## 8. 未確認・リスク

- 実機のカメラ解像度・MJPEG の実 fps、実回線での帯域と遅延。
- MediaPipe の 1 フレーム処理時間（CPU・メモリをいくつ積めば 15 fps を安定して出せるか）。#4 で測る。
- Cloud Run の WebSocket とインスタンス課金の実請求（公式ドキュメントの記載どおりか）。
- 東京リージョンの単価、無料枠の適用、egress の費用。
- 家の PC の時計ずれ（HMAC トークンの期限に影響。±60 秒）。NTP 同期を前提にする。
- 会場 Wi-Fi の実帯域・遅延・安定性。`--self-test` は目安で、展示中の変動は測れない。15 fps を保てない場合の認識精度は未確認。
- 同時接続 1 のため、2 台目のカメラや複数人での利用はできない（必要になったら別サービス・別接続に分ける）。
- 映像を保存しないため、誤検出の原因調査はログ（検出イベント）だけになる。


## 9. 会場（展示）での運用

### 9.1 起動と停止

- 起動順: クラウド（DB → backend → front → 認識）→ PC-A の `home-relay` → `home-camera`。
- 停止順: `home-camera` → `home-relay` → 認識を min 0 / 停止 → Cloud SQL を停止。
- `home-camera` が接続している間は認識のインスタンスが残り課金される。**止め忘れ防止**のため、停止後に `gcloud run services list` と `gcloud sql instances describe` で、認識が 0 台・DB が `NEVER` を確認する。
- 当日の詳細は [HOME-RUNTIME.md の「展示当日のチェックリスト」](./HOME-RUNTIME.md#8-展示当日のチェックリスト)。

### 9.2 会場での切り替え（PC-B のローカル認識）

会場 Wi-Fi が細い・不安定なときは、クラウド認識を止め、PC-B の `recognition` がカメラを直接読む。PC-B は PC-A と同じ LAN（ESP32 の共有ネットワーク）に置く。

1. PC-A の `home-camera` を止める（同じカメラを二重に読まない）。
2. PC-B で `recognition` を起動する。カメラは `CAMERA_SOURCE`、送信先は `GO_API_URL`。

```bash
cd recognition
CAMERA_SOURCE=http://192.168.1.50/stream \
GO_API_URL=https://<backend>/internal/detections \
GO_API_KEY=<internal-api-key> \
python -m gesture_recognition.main
```

3. PC-B のログで検出が出て、画面の操作ログに反映されることを確認する。
4. クラウド認識を使わない間は、`gcloud run services update remo-trace-recognition --min-instances=0` などで止める（課金を止める）。
5. クラウドに戻すときは、PC-B の `recognition` を止め、`home-camera` を再起動する。

- `GO_API_URL` は backend の `/internal/detections` を指す。クラウド backend が不安定でローカル backend を使う場合だけ、`http://127.0.0.1:8080/internal/detections` などへ向け直す。
- `GO_API_KEY` は backend の `INTERNAL_API_KEY` と同じ値。値は文書・リポジトリに書かない。
- 認識の判定・しきい値は変えない（入力元だけを切り替える）。

## 10. ライブプレビュー（展示用、#311）

会場で「いま何を認識しているか」を見せるため、`/live` ページにカメラ映像と手の骨格、判定中のモーション名・信頼度を重ねる。**元の映像経路（home-camera → recognition の `/ws/frames`）は変えない**。認識が受け取った最新フレームを再利用し、視聴者がいるときだけ配信する。

```mermaid
flowchart LR
  cam["ESP32 カメラ"] --> relay["home-camera"]
  relay -->|"/ws/frames（従来どおり）"| rec["recognition"]
  rec -->|"/preview（視聴者のときだけ）"| browser["/live のブラウザ"]
  front["front"] -->|"POST /api/preview/token"| backend["backend"]
  browser -->|"セッションでトークン取得"| front
```

### 10.1 仕組みと制限

| 項目 | 値 | 補足 |
|---|---|---|
| 配信経路 | recognition の `/preview` WebSocket | 同じポート（8080）の別パス。Cloud Run の公開 URL をブラウザが直接開く |
| 配信するフレーム | 最新の受信フレームのみ | 古いフレームは捨てる。映像は保存しない |
| fps | 最大 5（`PREVIEW_MAX_FPS`） | 視聴者がいないときは再エンコードもしない |
| 解像度 | 幅 640 以下（`PREVIEW_MAX_WIDTH`） | 縦横比は保つ。元が 640 以下なら拡大しない |
| JPEG 品質 | 65（`PREVIEW_JPEG_QUALITY`、60〜70 を想定） | 骨格は画像に焼き込まず、 landmark 座標を JSON で送る |
| 同時視聴者 | 4（`PREVIEW_MAX_VIEWERS`） | 超えた接続は 429。視聴者ごとの符号化はせず、1 回の符号化を全員に配る |
| Cloud Run の同時リクエスト | 6 | WebSocket は接続中も枠を 1 つ使う。取り込み 1 本 + 視聴 4 人 + 予備 1。取り込みの 1 本制限はアプリ側で維持（2 本目は 429） |
| トークン | 60 秒（backend が発行） | `Sec-WebSocket-Protocol` で渡す。URL・ログに出さない |
| 画像と骨格の対応 | フレーム番号で一致させる | 認識が取り込みに遅れたフレームには骨格を付けない（古い骨格を新しい映像に重ねない） |
| 映像の保存 | しない | メモリ上だけ。録画・公開はしない |

- **認証**: `POST /api/preview/token` は画面セッション必須。`PREVIEW_WS_URL` を設定するときは `ADMIN_PASSWORD` も必須で、認証を無効にした backend は起動しない（無効なまま起動した場合もハンドラが 503）。backend が `INTERNAL_API_KEY` を鍵に `v1.<exp>.<hex HMAC-SHA256>` を作り、recognition が同じ鍵（`GO_API_KEY`）で検証する。期限切れ・改ざん・欠落は 401。取り込み用の鍵（`/ws/frames`）とは経路も用途も分ける。
- **前提**: ブラウザが認識サービスへ直接つなぐため、認識サービスは `recognition_allow_unauthenticated=true`（公開）であること。守りはアプリ層のトークンで行う。非公開にすると `PREVIEW_ENABLED=false` になり、backend の `PREVIEW_WS_URL` も外れて `/live` は 503（利用できません）になる。公開にできない場合は、backend 中継（egress 増）か、この機能を無効のままにする。
- **無効時**: backend の `PREVIEW_WS_URL` が空、または recognition の `PREVIEW_ENABLED` が false なら、`/api/preview/token` は 503、`/live` は「利用できません」を表示する。既定は無効（ローカル開発の挙動を変えない）。
- **カメラ停止時**: 新しいフレームが `CAMERA_STALE_AFTER_SECONDS`（既定 3 秒）を超えると、サーバーは 2 秒おきに `{"type":"status","state":"waiting"}` を送る。画面は「映像待ち」を表示し、フレームが来れば自動で戻る。
- **切断時**: 画面は指数バックオフ（1 秒 → 最大 30 秒）で、トークンを取り直して再接続する。

### 10.2 帯域の見積もり

プレビューは **視聴者がいる間だけ、視聴者 1 人あたり** 次を追加する。

| 条件 | 1 フレーム | 5 fps の帯域 | 備考 |
|---|---|---|---|
| 640×480・品質 65・30 KB | 30 KB | 約 1.2 Mbps | 見込み（シーン依存） |
| 640×480・品質 65・40 KB | 40 KB | 約 1.6 Mbps | 余裕を見た上限 |
| 視聴者 2 人 | 同上 | 約 2.4〜3.2 Mbps | 符号化は 1 回、送信だけ 2 倍 |

- これは認識サービスの **egress（外向き通信）** を増やす。誰も `/live` を開いていなければ増えない（接続が無ければ符号化も送信もしない）。
- 家 → 認識の上り（ingress）は変えない。既存の 15 fps の経路はそのまま。
- 実測は下の手順で行い、この表を実測値で置き換える。会場 Wi-Fi が細い場合は `/live` を開かない、または fps を下げる（`PREVIEW_MAX_FPS=2`）。

### 10.3 実測手順

1. 配備後、`/live` を開いた状態でブラウザの開発者ツール → Network → WS → `/preview` を選ぶ。
2. 10 秒間の受信バイト数（Messages の Data 合計）を記録し、`バイト数 ÷ 10 × 8` で Mbps を出す。
3. フレーム数も記録し、`フレーム数 ÷ 10` が 5 fps 以下であることを確認する。
4. 視聴者を 0 人（タブを閉じる）にし、認識のログにプレビューの符号化・送信が出ないこと、Cloud Run の egress が増えないことを確認する。
5. 結果を作業メモに残し、上の表と食い違う場合はこの節を直す（実測値と日付を書く）。

- 確認すること: `/live` で骨格・判定名・信頼度が見える、遅れが体感 1 秒以内、映像待ちから復帰する、トークンなし・期限切れで 401 になる。
- 未確認（2026-12-10 時点）: 実機カメラ・実 Cloud Run での fps、遅延、egress の実測。手元のテストは模擬フレームで確認している。
