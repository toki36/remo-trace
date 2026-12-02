# v2 クラウド公開の総点検（2026-12-02 時点）

v2 の各 PR を突き合わせ、**このままでは公開時にどこで詰まるか**、**軍曹が何をどの順で行うか**を 1 枚にまとめる。設計は [cloud-architecture.md](./cloud-architecture.md)。

`docs/DEPLOY.md`（#129 で作成中）は、この文書を書いた時点ではまだありません。マージ後にこの行へリンクを追記します。それまでは本文書の「軍曹がやること」と、`infra/README.md`・`.github/workflows/deploy-*.yml` のコメントを参照してください。

## 1. 点検した版

| 内容 | ブランチ / PR | 確認した主なファイル |
|---|---|---|
| 構成・費用・停止方針 | `main`（#130 マージ済み） | `docs/cloud-architecture.md` |
| 実行時設定・正常終了 | #131 `issue-126` | `front/app/lib/runtimeConfig.ts`、`backend/cmd/server/main.go` |
| Terraform | #132 `issue-121` | `infra/*.tf`、`infra/README.md` |
| 認証 | #134 `issue-123` | `backend/internal/api/auth.go`、`front/app/routes/api-proxy.ts` |
| deploy / stop | #135 `issue-128` | `.github/workflows/deploy-app.yml`、`deploy-stop.yml` |
| 中継役・命令キュー | #136 `issue-125` | `home-relay/`、backend の `/api/relay/*` |

いずれも未マージ。**#134 は #131 の後、#135 は #132 の後、#136 は #134 の後**にマージする前提で読んだ。

## 2. 通しの点検結果

### 2.1 成立している部分

- **家 → クラウドの外向き通信だけ**で閉じている（recognition の `GO_API_URL`、中継役のポーリング）。
- **ブラウザの経路**: front が `/api/*` を中継するため、Cloud Run で front と backend が別の `*.run.app` でも Cookie が成立する（#134）。SSE も同じオリジン。
- **backend の保護**: `/api/*` はセッション、`/internal/detections` は `X-API-Key`、`/api/relay/*` は `X-Relay-Token`。`/healthz` と `/api/healthz` は公開（#134、#136）。
- **起動順**: DB（プライベート IP）→ backend（Direct VPC egress・起動プローブ `/healthz`）→ front（`BACKEND_PUBLIC_URL`）。Terraform の `depends_on` と deploy workflow の DB 起動待ちが対応している。
- **停止**: `gcloud sql instances patch --activation-policy=NEVER` + Cloud Run `--min-instances=0`（#135）。Terraform は `activation_policy` を管理しないため、停止後の `apply` で勝手に起動しない。
- **秘密**: Secret Manager は「器」だけを作り、値は Terraform/state/リポジトリに入れない（#132）。

### 2.2 矛盾・抜け（公開前に直す必要があるもの）

| # | 症状 | 根拠 | 影響 |
|---|---|---|---|
| A | **認証用の秘密が Cloud Run に渡っていない** | `infra/cloud_run.tf` の backend env は `DATABASE_URL`・`ALLOWED_ORIGINS`・`TUYA_DRY_RUN` のみ。`deploy-app.yml` も `--update-secrets "DATABASE_URL=..."` だけ | `ADMIN_PASSWORD` / `SESSION_SECRET` / `INTERNAL_API_KEY` / `AUTH_REQUIRED` が入らず、**backend は認証なしで公開される**（#134 の保護が効かない） |
| B | **`admin-password` の秘密が無い** | `infra/variables.tf` の `secret_names` に `admin-password` が無い（`admin-session-secret` はある） | 画面ログインのパスワードを Secret Manager から渡せない |
| C | **`ALLOW_UNAUTHENTICATED` が front/backend 共通** | `deploy-app.yml` は同じフラグで両サービスを公開/非公開にする | 片方だけ公開できない。front を公開して backend を閉じると、家の recognition・中継役が IAM トークンを持たず**届かなくなる**（#136 は `X-API-Key` / `X-Relay-Token` のみ） |
| D | **夜間停止に「朝の自動起動」が無い** | `deploy-stop.yml` の `schedule` は 23:00 の停止だけ。`start` は手動 | 設計・費用の「8 時間停止（月 487 時間稼働）」が成立せず、**実費は 24/7 に近づく**（次回 deploy は DB を起動する） |
| E | **Secret Manager の名前と env 名の対応が未定義** | 秘密は `internal-api-key` / `relay-token` / `admin-session-secret`、コードは `INTERNAL_API_KEY` / `RELAY_TOKEN` / `SESSION_SECRET` | 手作業で取り違えやすい。deploy の `--set-secrets` を決める必要がある |
| F | **CI が infra / workflow / 中継役を検証しない** | `ci.yml` の 6 ジョブは backend・front・recognition・recognition-image・compose・micon。`terraform validate`・`actionlint`・`home-relay` の pytest が無い | 壊れた Terraform / workflow / 中継役がマージされても気づけない |
| G | **front の `VITE_API_BASE_URL` build arg が残っている** | `front/Dockerfile` の `ARG VITE_API_BASE_URL=...`。ブラウザはもう使わない（#134 で同一オリジン化） | 実害はないが、設定を変えても効かないと誤解しやすい |
| H | **relay の backend API が未マージの #134 に依存** | #136 の PR は #134 の前の `issue-123` を基点にしており、`/api/relay` の追加と #134 の認証が同じ `handler.go` を触る | マージ順を誤ると競合。**#134 → #136** の順で取り込む |
| I | **`docs/DEPLOY.md` が未作成** | #129 を実装係2が作成中（この点検の時点で PR なし） | 軍曹の手順書が未着。本文書で暫定の順序を示し、#129 のマージ後にリンクを追記する |

### 2.3 判断が必要な点（どちらかに決める）

1. **backend を公開するか**
   - 家の recognition・中継役は Cloud Run の IAM 認証を持たない。**backend はネットワーク的に公開（`--allow-unauthenticated`）し、アプリの鍵で守る**のが現実的。#134 の中継は ID トークンにも対応しているが、家側の 2 つはトークンを取れない。
   - その場合 `ALLOW_UNAUTHENTICATED=true` が front と backend の両方に必要（C）。backend の公開は「アプリ認証で守る」前提で許容する。
2. **朝の起動を自動化するか**（D）
   - 8 時間停止を守るなら 07:00 JST の `start` を schedule に追加する（`production-nightly` を共用）。
   - 手動のままなら、費用は 24/7（約 $10.2/月）で見積もる。

## 3. 軍曹がやること（順番）

### 準備（1 回だけ）

1. GCP プロジェクト・請求先を決め、必要な API を有効化する（`infra/README.md` の前提を参照）。Terraform state 用のバケットを用意する。
2. `infra/terraform.tfvars` を作る（`terraform.tfvars.example` をコピー。**値はコミットしない**）。`billing_account` と予算額を入れる。
3. ドメインを使わない場合は Cloud Run の既定 URL のままでよい（front だけを公開する）。

### 最初の apply（段階的）

4. `infra/README.md` の順で、レジストリ・DB・Secret の器・ネットワーク → 初回イメージ push → 全体 apply。**Terraform は値も秘密も作らない**。
5. Cloud SQL に DB ユーザーを作り、`database-url` の値を入れる。
6. 次の秘密の値を入れる（名前は §2.3 の決定後、deploy の `--set-secrets` と対応させる）:
   - `admin-password`（新規に器を追加。画面ログインのパスワード）
   - `admin-session-secret`（16 文字以上）
   - `internal-api-key`（recognition と共有）
   - `relay-token`（中継役と共有）
   - 必要なら `tuya-access-id` / `tuya-secret-key`
7. **A〜D の修正をマージしてから** deploy する（このままだと backend が認証なしで公開される）。修正内容は「§4 未解決」を参照。

### 公開

8. GitHub の environment `production`（承認あり）と `production-nightly`（承認なし）、および vars を設定する（一覧は `deploy-app.yml` の先頭コメント）。
9. `deploy-app` を手動実行（承認）。front の URL と backend の URL を控える。
10. 確認:
    - `front/healthz` が 200、`front/api/healthz` が 200。
    - front の URL を開くとログイン画面。ログイン → ダッシュボード → 操作ログが流れる。
    - 未ログインで `front/api/cameras` が 401。
    - 家の recognition を `GO_API_URL=https://<backend>/internal/detections`、`GO_API_KEY=<internal-api-key>` で起動し、検出が届く。
    - 中継役を `CLOUD_API_URL=https://<backend>`、`RELAY_TOKEN=<relay-token>` で起動し、赤外線が動く。
11. 夜間運用: 8 時間停止にするなら朝の起動を追加してから `deploy-stop` を有効にする。手動運用なら 23:00 の停止だけが動く。

### 終了・後片付け

12. デモ後は `deploy-stop` の `stop`（DB 停止・min 0）。データは残る。
13. 完全に消す場合は Cloud Run サービス削除 → Cloud SQL 削除 → 予算・WIF の後片付け（Terraform の `deletion_protection` を false にして `destroy`）。

## 4. 未解決（コードは変えず、issue で起票係へ）

- A〜E: infra / deploy の認証・公開設定。**公開前に必須**。
- D: 朝の自動起動（費用の前提）。
- F: CI に `terraform validate`・`actionlint`・`home-relay` を追加。
- G: 使わなくなった build arg の整理（任意）。
- I: `docs/DEPLOY.md`（#129、作成中。マージ後にこの文書からリンクする）。

## 5. 秘密が無いことの確認

- `git ls-files` に `.env`・`*.tfvars`・`tfstate` は無い。
- リポジトリ全体を秘密のパターン（秘密鍵、`AIza...`、`ghp_...`、`sk-...`）で検索し、該当なし。
- `docker-compose.yml` の `remo_trace_dev` / `dev-mock-ir-key` はローカル専用の固定値で、本番では使わない（ファイル冒頭に明記済み）。
- 実値のパスワード・トークン・API キーは、この文書にも PR にも書いていない。

## 6. 未確認

- 実際の GCP プロジェクトでの `terraform plan/apply`、Cloud Run・Cloud SQL の起動と疎通（この点検では CLI を実行していない）。
- asia-northeast1 の Cloud SQL 実単価、Cloud Run の egress、バックアップ使用量。
- 認証付き backend を中継する構成（front の実行用 SA に `roles/run.invoker`）での ID トークン取得。
- 実機 ESP32・実カメラ・実 Tuya での動作。
- #132〜#136 の最終マージ後の差分（マージ後に再点検する）。

## 7. v2 でやらないこと

- クラウドから家への inbound 接続（ポート開放・VPN・トンネル）。
- カメラ映像のクラウド送信・保存。
- 複数ユーザー・権限管理（ログインは 1 つの共有パスワード）。
- マルチリージョン・HA 構成。
- 実認証情報のリポジトリ保管、Terraform での秘密の値の管理。
