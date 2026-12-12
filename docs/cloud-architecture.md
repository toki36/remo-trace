# クラウド構成（v2・Google Cloud 前提）

| 項目 | 内容 |
|---|---|
| 文書種別 | 設計（実装前の合意用） |
| 対象 | 軍曹・開発担当・レビュー担当 |
| 作成日 | 2026-12-02 |
| 前提 | Google Cloud。画面と API は Cloud Run、DB は Cloud SQL、イメージは Artifact Registry、秘密は Secret Manager。認識・カメラ・赤外線は家に残す。 |

この文書は設計だけを扱う。Terraform・workflow・コードは含まない。数値は 2026-12-02 時点の公開価格をもとにした概算で、確定額ではない。

## 1. 目的と範囲

- 軍曹が「deploy / stop で運用できる」と判断するための材料を揃える。
- 対象: 全体構成、サービスの選定、通信方向、認証と秘密、起動と停止、費用の概算、現行コードとの差分。
- 対象外: 実際の配備・停止の実行、クラウドアカウント・課金・認証情報の作成、Terraform と workflow の実装、アプリのコード変更。

## 2. 全体構成

```mermaid
flowchart LR
  subgraph Cloud["Google Cloud（asia-northeast1 案）"]
    front["Cloud Run: front<br/>React Router（SSR）"]
    backend["Cloud Run: backend<br/>Go API"]
    sql[("Cloud SQL<br/>PostgreSQL 16")]
    ar["Artifact Registry<br/>コンテナイメージ"]
    sm["Secret Manager<br/>秘密"]
  end

  subgraph Home["家（LAN）"]
    rec["recognition<br/>認識ワーカー"]
    cam["ESP32 カメラ<br/>MJPEG"]
    ir["ESP32 赤外線<br/>コントローラー"]
    relay["中継役<br/>（v2 で追加）"]
  end

  browser["ブラウザ"] -->|HTTPS| front
  front -->|HTTPS /api| backend
  rec -->|HTTPS /internal/detections<br/>API キー| backend
  relay -->|HTTPS ポーリング<br/>赤外線コマンド取得| backend
  relay -->|LAN HTTP| ir
  rec -->|LAN HTTP MJPEG| cam
  backend -->|TCP 5432<br/>Direct VPC egress| sql
  backend -->|秘密の取得| sm
  ci["GitHub Actions"] -->|push| ar
  ar -->|pull| front
  ar -->|pull| backend
```

- 通信は**家 → クラウド**の外向きだけにする。クラウドから家へ接続しに行かない（NAT・ポート開放・VPN を不要にするため）。
- 認識イベントは家の recognition から backend へ送る（現行の `/internal/detections` と同じ形）。
- 赤外線は、家の中継役が backend をポーリングしてコマンドを取り、LAN 内の ESP32 に送る（v2 で追加）。ポーリング間隔は未決定。費用の試算では 5 秒間隔を仮に置く（第 8 節）。
- ブラウザは Cloud Run の front だけを見る。front は backend の URL を実行時に知る必要がある（現行はビルド時に固定。第 7 節）。

## 3. 家とクラウドの分担

| 機能 | 置き場所 | 理由 |
|---|---|---|
| 画面（front） | Cloud Run | どこからでも見られる。静的配信と SSR をマネージドで運用 |
| API（backend） | Cloud Run | 認識イベントの受付、操作の記録、管理 API |
| DB（PostgreSQL） | Cloud SQL | 現行のスキーマ・マイグレーションをそのまま使う |
| コンテナイメージ | Artifact Registry | Cloud Run の取得元。同一リージョンなら転送無料 |
| 秘密 | Secret Manager | DB パスワード、API キー等をコード・イメージに含めない |
| 認識ワーカー（recognition） | 家 | カメラ映像をクラウドへ送らない。MediaPipe を家の PC で実行 |
| カメラ（ESP32） | 家 | 同一 LAN の MJPEG。映像は保存しない |
| 赤外線（ESP32） | 家 | 家電の近くに置く。クラウドから直接届かない |
| 中継役（v2 で追加） | 家 | クラウドのコマンドをポーリングで取りに行き、赤外線へ送る |

## 4. サービスの選定

### 4.1 Cloud Run（front / backend）

| 項目 | front | backend |
|---|---|---|
| ランタイム | コンテナ（`front/Dockerfile`） | コンテナ（`backend/Dockerfile`） |
| ポート | Cloud Run が渡す `PORT`（既定 8080）。コンテナは `PORT` に従う | 同左（現行の `PORT`、既定 8080） |
| CPU / メモリ | 1 vCPU / 512 MiB（案） | 1 vCPU / 512 MiB（案） |
| 最小インスタンス | 0 | 0（展示中は 1） |
| 最大インスタンス | 2 | 3（展示中は 1） |
| 同時実行 | 80（案） | 20（案、DB 接続数を抑える） |
| ヘルスチェック | 起動プローブを `/`（HTTP 200） | 起動プローブを `/healthz`（DB へ Ping） |
| 終了 | SIGTERM で終了（Cloud Run の猶予は既定 10 秒） | SIGTERM で HTTP 停止と赤外線学習の停止（現行 `main.go`） |

- 最小インスタンスを 0 にする理由: 待機中の CPU 課金を避ける。デモ規模ではコールドスタートを許容する。
- 最小インスタンス 1 にすると、1 vCPU・512 MiB でおおよそ **$9.7/月/サービス**（CPU $6.48 + メモリ $3.24、後述の単価で計算）になる。常時起動が必要になった場合だけ検討する。
- **backend の台数は変数**: `backend_min_instances` / `backend_max_instances`（既定 0 / 3、`docs/DEPLOY.md` §6.10）。展示中は **1 / 1** にして、ログの即時反映とコールドスタート対策を両立する。ログの SSE（`/api/logs/stream`）は backend のプロセス内 `LogHub` から配信するため、複数台ではログを保存した台と SSE の接続先が別になり、push が届かない。画面側は 5 秒ごとの再取得を保険にしている（`GET /api/logs` の呼び出しは増えるが、デモ規模では小さい）。通常は SSE で即時反映する。
- **反映と一時的な上限超過**: 既存環境へは `terraform apply`、または Deploy app（GitHub vars の `BACKEND_MIN_INSTANCES` / `BACKEND_MAX_INSTANCES`）で反映する。Cloud Run の上限はリビジョンごとなので、旧リビジョンが最大 3 台のまま新しい 1 台へ切り替える間は、一時的に合計 4 台になり得る（以後の切替は 1+1=2）。その間は保存側と SSE が別リビジョンに当たり得る。画面は約 5 秒ごとの再取得に依存するため、遅れは約 5 秒より長くなることもある（通信失敗・負荷時）。**「最大 5 秒」は保証しない。** 急増時は 1 台に集中し、同時実行の上限では待機または 5xx、SSE 切断が起き得る。SSE が切れたら再接続し、再取得で復帰する。front のプロキシ経由のバッファリングによる遅延は未確認。
- 展示中は可用性が 1 インスタンス分に下がる（再起動中は SSE が切れ、5 秒の再取得で復帰）。通常の 0 / 3 に戻せば元の可用性に戻る。将来、Postgres の LISTEN/NOTIFY で複数インスタンス配信にできる。

### 4.2 Cloud SQL（PostgreSQL）

| 項目 | 案 | 備考 |
|---|---|---|
| エディション | Enterprise | 現行の PostgreSQL 16 を使う |
| マシン | `db-f1-micro`（共有 CPU、0.6 GiB） | デモ用の最小。接続数に上限がある |
| 代替 | `db-g1-small`（1.7 GiB）/ `db-custom-1-3840` | 接続不足・メモリ不足なら上げる |
| 可用性 | 単一ゾーン | HA はコストが約 2 倍。デモでは不要 |
| ストレージ | SSD 10 GiB | 現行データ量は小さい |
| バックアップ | 自動バックアップ（保持 7 日案） | ストレージ使用量に応じて課金 |
| 接続 | プライベート IP のみ（パブリック IP なし） | Cloud Run から Direct VPC egress で VPC に入り、DB のプライベート IP へ TCP 5432 で接続する |
| リージョン | asia-northeast1（東京）案 | 家（日本）からの往復を短くする前提。家の場所が違う場合は最寄りに変える |

- マイグレーションは backend 起動時に埋め込み SQL を適用する（現行どおり）。`schema_migrations` を排他ロックするため、複数インスタンスでも直列化される。
- 到達経路は 1 つに固定する: **Cloud Run（Direct VPC egress）→ VPC → Cloud SQL のプライベート IP:5432**。設計と設定例をこの経路に揃え、Cloud SQL コネクタの `/cloudsql/...` ソケット方式は使わない（同一文書内で 2 方式を併記しない）。
- `DATABASE_URL` はプライベート IP への TCP 接続にする（例: `postgres://USER:PASSWORD@10.0.0.3:5432/DBNAME?sslmode=require`）。値は Secret Manager から渡し、IP は固定で文書に書かない（`terraform output` 等で受け渡す想定）。
- 併せて必要なもの: Cloud Run の Direct VPC egress 設定（サブネット指定、`private-ranges-only`）、Cloud SQL のプライベート IP 接続用の VPC と、DB への 5432 を許可するファイアウォール（Cloud Run のサブネットからのみ）。
- この構成では DB にパブリック IP を付けないため、待機中の IPv4 課金は発生しない。

### 4.3 Artifact Registry

- Docker リポジトリを 1 つ（`remo-trace`）作り、front / backend のイメージを push する。
- Cloud Run と同じリージョンに置く（同一ロケーション間の転送は無料）。
- 世代は直近 5 個程度を残すクリーンアップポリシーを想定（ストレージ課金を抑える）。

### 4.4 Secret Manager

| 秘密 | 使う側 | 内容（値は書かない） |
|---|---|---|
| `database-url` | backend | Cloud SQL のプライベート IP へ TCP 接続する URL（ユーザー・パスワードを含む） |
| `internal-api-key` | backend / recognition | 家の recognition が `/internal/detections` を呼ぶための鍵 |
| `relay-token` | backend / 中継役 | 家の中継役がコマンドを取得するためのトークン |
| `admin-session-secret` | front / backend | 画面ログインのセッション署名（v2 の認証で追加） |
| `tuya-access-id` / `tuya-secret-key` | backend | Tuya 実機を使う場合のみ。使わないなら `TUYA_DRY_RUN=true` |
| `ir-controller-api-key` | 家（中継役） | クラウドには置かない。ESP32 と中継役の間で使う |

- 秘密の値はリポジトリ・イメージ・ログ・チャットに書かない。GitHub Actions から GCP へは鍵ファイルを使わず、Workload Identity Federation を想定する（v2 の infra）。

## 5. 通信方向と認証（v2 の設計方針）

| 経路 | 方向 | 認証 | 備考 |
|---|---|---|---|
| ブラウザ → front | 外向き（HTTPS） | 画面ログイン（v2 で追加） | 未認証の公開は避ける |
| front → backend | 内向き（HTTPS） | 画面セッション / API キー（v2） | Cloud Run 間は同一リージョン |
| recognition → backend | 家 → クラウド | `internal-api-key` | `/internal/detections` |
| 中継役 → backend | 家 → クラウド | `relay-token` | ポーリングでコマンド取得 |
| backend → Cloud SQL | 内向き | DB ユーザー | Direct VPC egress 経由でプライベート IP:5432 へ TCP |
| クラウド → 家 | **しない** | — | ポート開放・VPN を持ち込まない |

現行コードは認証がない（ローカル前提）。v2 の認証は別の実装項目で追加する。この文書では「どこに何の鍵が必要か」だけを決める。

## 6. 起動と停止

### 6.1 配備（手動 deploy）

1. GitHub Actions の手動実行「deploy」（環境の承認を必須にする）。
2. front / backend のイメージをビルドし、Artifact Registry へ push（タグはコミット SHA）。
3. Cloud SQL を起動し、必要ならマイグレーションを確認（backend 起動時に適用）。
4. backend を新しいイメージでデプロイ（環境変数と秘密を設定、Direct VPC egress とサブネットを設定）。
5. front をデプロイ（backend の URL を渡す）。
6. `/healthz` と `/` の応答を確認する。

### 6.2 停止（手動 stop）

- **Cloud SQL を停止する**（activation policy を NEVER にする）。起動中のインスタンス課金が止まり、ストレージとバックアップだけが残る。
- Cloud Run は最小インスタンス 0 のため、待機中の課金はない。サービスは残したままでよい（リクエストが来ると DB エラーになるが、DB を止めているので実質停止）。
- 停止中も家の中継役はポーリングを続ける。届いたリクエストは Cloud Run が受け付けてしまい（起動・課金対象になり得る）、DB が必要な処理はエラーになる。そのため中継役は失敗時に間隔を広げ（例: 5 秒 → 60 秒）、失敗を握りつぶして再試行する。ポーリング自体の費用は第 8 節。
- 停止前に取得済み・未処理だった命令は残り得る（中継役が受け取ったが送信前のもの、backend が受けて未返却のもの）。停止中に来た命令は DB が止まっているため保存できず失敗し得る（画面も止めているので通常は起きない）。**再開時に残った命令をどう扱うか（再送、期限切れ、二重実行の防止）は #125 の要件に従う**。この文書では、停止を理由に命令を黙って捨てないことだけを前提にする。
- 完全に消したい場合は Cloud Run サービスを削除してもよい。deploy で再作成できるが、URL や設定は作り直しになるため通常は残す。
- 停止中も**ストレージ・バックアップ・（パブリック IP を付けた場合）IPv4** は課金対象。IPv4 を避けるためプライベート IP にする。
- 再開は Cloud SQL の起動（数分）＋必要なら deploy。DB のデータは残る。

### 6.3 夜間の自動停止（v2 で追加）

- 実装（#128 / #242）: GitHub Actions の `deploy-stop.yml` が毎日 23:00 JST（14:00 UTC）に Cloud SQL を停止（`activationPolicy=NEVER`）する。承認なしの environment `production-nightly` で動き、concurrency（`queue: max`）で重複実行を防ぐ。**朝の自動起動は行わない**（#242）。再開は軍曹の手動 start（Start / Stop app）または deploy による。
- Cloud Run は 0 インスタンスに縮むが、中継役のポーリングでリクエストが来ると都度起動する。停止中の中継役の扱いは 6.2 のとおり（失敗時に間隔を広げる）。
- 停止は翌朝も続くため、DB の停止時間は 23:00 から手動 start までの長さで決まる（8 時間固定ではない）。稼働時間はその残り（手動 start から次の自動停止（23:00 JST）まで）になる。第 8 節の「8 時間停止」は試算の一例（概算・未確認）。
- 停止中は画面・API がエラーになる。デモの時間帯だけ起動する運用を想定する。

## 7. 現行コードとの照合

| 項目 | 現状（main） | クラウド設計での扱い | 状態 |
|---|---|---|---|
| front の待受 | コンテナは `PORT` に従う（Dockerfile の既定 8080、compose は 3000） | Cloud Run の `PORT`（8080）で待受 | 変更不要 |
| front の API 接続先 | 実行時設定（`front/app/lib/runtimeConfig.ts`）: `BACKEND_INTERNAL_URL` → `BACKEND_PUBLIC_URL` → `VITE_API_BASE_URL` → ビルド時の値 → 既定値。ブラウザは同一オリジンの `/api` を `front/app/routes/api-proxy.ts` が backend へ中継 | Cloud Run の front に `BACKEND_PUBLIC_URL` を渡す（`deploy-app.yml`） | 実装済み（#126） |
| backend の待受 | `PORT`（既定 8080）、`/healthz` で DB を Ping | そのまま | 変更不要 |
| DB | `DATABASE_URL`（PostgreSQL）、起動時に `internal/store/migrations` を適用 | Cloud SQL の URL に差し替え | 変更不要（設定のみ） |
| CORS | `ALLOWED_ORIGINS`（既定は localhost/127.0.0.1:5173） | Cloud Run の front URL を設定（`deploy-app.yml` が配備時に渡す） | 設定 |
| Tuya | `TUYA_DRY_RUN` の既定は false。compose は true | 実機を使うなら秘密を設定、使わないなら true | 運用判断 |
| 赤外線 | `IR_CONTROLLER_URL` へ直接 HTTP するモードと、`IR_RELAY_MODE=true` で `POST /api/relay/ir/commands/claim` から中継役が取得するモード（`home-relay/`） | クラウドから家へ届かないため、家の中継役がコマンドを取得して LAN の ESP32 へ送る | 実装済み |
| recognition | compose に含めず、`GO_API_URL`（既定 `/internal/detections`）へ送信する。`GO_API_KEY` を設定したときだけ `X-API-Key` を付ける（Cloud Run 配備は Secret Manager の値を必ず設定） | Cloud Run の認識サービス（WS 入力。`docs/cloud-recognition.md`）で動かし、backend へ HTTPS + API キー | 実装済み |
| compose | db / backend / front / mock-ir の 4 サービス | クラウドでは db を Cloud SQL、mock-ir は使わない（中継役の模擬に使う） | 設計どおり |
| CI | `ci.yml` の 13 ジョブ（backend / front / recognition / recognition-image / recognition-e2e / compose / prod-like / micon / terraform / actionlint / home-relay / home-camera / scripts） | 手動の `deploy-app.yml`（Deploy app）と `deploy-stop.yml`（Start / Stop app、夜間停止）を追加済み | 実装済み（#128 / #242） |
| 認証 | ローカル（compose）は `ADMIN_PASSWORD`・`INTERNAL_API_KEY` が空なら無効（作業用の既定）。設定すると画面ログイン（セッション Cookie）と `/internal/*` の `X-API-Key` が有効になる。`/api/relay` は `RELAY_TOKEN` 未設定なら 503 で無効、設定時は `X-Relay-Token` 必須 | Cloud Run は `AUTH_REQUIRED=true` で、画面ログインと内部 API の鍵を必須にする（`ADMIN_PASSWORD`・`SESSION_SECRET`・`INTERNAL_API_KEY`・`RELAY_TOKEN` は Secret Manager から） | 実装済み（#123） |

## 8. 費用の概算

### 8.1 前提

- リージョン: asia-northeast1（東京）案。以下の単価は、断りがない限り公式ページの既定（us-central1）のリスト価格。東京の Cloud SQL は地域係数で変わるため**未確認**。
- 稼働: 月 730 時間。
- 利用量（デモ）: front 2,000 リクエスト/月、backend 10,000 リクエスト/月。1 リクエストあたり front 0.3 秒・backend 0.1 秒、1 vCPU・512 MiB。検出イベントは約 3,000 件/月を backend の上記に含む。
- 中継役のポーリング: 頻度は未決定のため、試算では **5 秒間隔（仮）**を使う。30 日で 2,592,000 ÷ 5 = **約 518,400 リクエスト/月**で、上記 backend の 10,000 件とは別に数える。1 回 0.1 秒と仮定（実際の 204 応答はもっと短い見込み）。
- DB: `db-f1-micro`、SSD 10 GiB、バックアップ 10 GiB、24 時間稼働（夜間停止の案は別行）。ストレージとバックアップは停止中も月全体で課金される。
- 画像: front + backend で 0.5 GiB 未満（Artifact Registry の無料枠内）を想定。
- 秘密: 6 バージョン以内、アクセス 1 万回/月未満。
- 外部への通信（ブラウザへの応答）は小さい想定。**正確な egress は未確認**。

### 8.2 単価（出典）

価格は 2026-12-02 に各ページを取得して確認した。税・為替・無料トライアルのクレジットは考慮しない。

| サービス | 単価 | 出典 |
|---|---|---|
| Cloud Run（リクエスト課金） | CPU $0.000024/vCPU 秒、メモリ $0.0000025/GiB 秒、リクエスト $0.40/100 万 | https://cloud.google.com/run/pricing |
| Cloud Run 無料枠 | 180,000 vCPU 秒、360,000 GiB 秒、200 万リクエスト/月 | 同上 |
| Cloud Run 最小インスタンスの待機 | CPU $0.0000025/vCPU 秒（メモリも同額/GiB 秒） | 同上 |
| Cloud SQL `db-f1-micro` | $0.0105/時（単一ゾーン、共有 CPU） | https://cloud.google.com/sql/pricing |
| Cloud SQL SSD | $0.000232877/GiB 時（約 $0.17/GiB 月） | 同上 |
| Cloud SQL バックアップ | $0.000109589/GiB 時（約 $0.08/GiB 月） | 同上 |
| Cloud SQL パブリック IPv4（待機時） | $0.01/時 | 同上 |
| Artifact Registry | 0.5 GiB まで無料、それ以上 $0.000136986/GiB 時（約 $0.10/GiB 月） | https://cloud.google.com/artifact-registry/pricing |
| Secret Manager | 6 バージョンまで無料、それ以上 $0.000082192/バージョン時（約 $0.06/月）、アクセス 1 万回まで無料、以降 $0.03/1 万回 | https://cloud.google.com/secret-manager/pricing |

### 8.3 月額の概算

| 項目 | 計算 | 月額（USD） |
|---|---|---|
| Cloud SQL `db-f1-micro`（24/7） | $0.0105 × 730 | 7.67 |
| Cloud SQL SSD 10 GiB | $0.000232877 × 730 × 10 | 1.70 |
| Cloud SQL バックアップ 10 GiB | $0.000109589 × 730 × 10 | 0.80 |
| Cloud Run front / backend（通常の利用） | 無料枠内（上記の利用量） | 0.00 |
| Cloud Run ポーリング（5 秒間隔・約 52 万回） | リクエスト 0.52M（無料 2M 以内）、CPU 約 52,000 vCPU 秒（無料 180,000 以内）、メモリ約 26,000 GiB 秒（無料 360,000 以内） | 0.00 |
| Artifact Registry | 0.5 GiB 未満 | 0.00 |
| Secret Manager | 6 バージョン以内・1 万回未満 | 0.00 |
| **合計（24 時間稼働）** | | **約 10.2** |
| 夜間停止（23:00〜翌朝の手動 start まで。8 時間/日を例に DB 稼働 約 487 時間） | インスタンス 5.11 + SSD・バックアップ 2.50 | **約 7.6** |
| 夜間停止（12 時間/日、DB 稼働 365 時間・別案） | 3.83 + 2.50 | 約 6.3 |

- 夜間停止は DB のインスタンス課金だけを減らす。SSD とバックアップは停止中も課金されるため、8 時間停止を例にしても 24 時間稼働から約 $2.6 しか下がらない。実際の削減は手動 start までの長さで変わる。
- ポーリングは 5 秒間隔なら無料枠内。1 秒間隔まで上げると約 259 万リクエスト/月になり、無料枠を超えて**約 $2.1/月**（リクエスト $0.24 + CPU $1.90、メモリは無料枠内）。間隔を詰める場合はこの分が加算される。
- パブリック IP を付けたまま停止すると、待機中の IPv4 で約 $7.3/月が加算され得る（**未確認**。プライベート IP にして避ける）。
- 常時起動が必要になり最小インスタンスを 1 にすると、1 サービスあたり約 $9.7/月が加算される（前掲の単価で計算）。デモでは 0 のままにする。
- Cloud SQL を `db-g1-small` に上げるとインスタンス課金は約 $25.6/月（$0.035 × 730）、`db-custom-1-3840` は CPU $30.15 + メモリ $19.16 で約 $49.3/月（いずれも us-central1 のリスト価格）。
- 東京の Cloud SQL 実価格、egress、バックアップの実使用量は**未確認**。配備前に Pricing Calculator で確認する。

## 9. 未確認・リスク

- asia-northeast1 の Cloud SQL の実単価（地域係数）。Pricing Calculator で要確認。
- パブリック IPv4 の待機課金が停止中のインスタンスにも適用されるか。プライベート IP 前提にして回避する。
- Cloud Run からインターネットへの egress 費（ブラウザへの応答）。デモ規模では小さい見込みだが未確認。
- `db-f1-micro` の接続数上限（約 25）と Cloud Run の同時実行・最大インスタンスの組み合わせ。不足する場合は `db-g1-small` 以上に上げる。
- 家の中継役（ポーリング間隔、コマンドの冪等性、ESP32 との再試行）は v2 の実装項目。費用は 5 秒間隔を仮置きした。間隔は未決定で、詰めるほど費用が増える（第 8 節）。
- 画面の API 接続先の実行時設定、認証、deploy / stop の workflow、Terraform は v2 で実装済み（手順は `docs/DEPLOY.md`）。実クラウドでは、スモークテストまで確認した。認識サービスは未有効化で、実機を含む通し試験は未実施。
- 認識ワーカーは映像をクラウドへ送らない（イベントのみ）。映像の egress は発生しない前提。
