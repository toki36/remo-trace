# v2 クラウド公開の総点検（2026-12-02 時点）

v2 の各 PR を突き合わせ、**このままでは公開時にどこで詰まるか**、**軍曹が何をどの順で行うか**を 1 枚にまとめる。設計は [cloud-architecture.md](./cloud-architecture.md)。

`docs/DEPLOY.md` は #129（PR #138、`issue-129`）で作成中。突き合わせ結果は §2.4 に記載し、#138 のマージ後にこの行へリンクを 1 行追記する。

## 1. 点検した版

| 内容 | ブランチ / PR | 確認した主なファイル |
|---|---|---|
| 構成・費用・停止方針 | `main`（#130 マージ済み） | `docs/cloud-architecture.md` |
| 実行時設定・正常終了 | #131 `issue-126` | `front/app/lib/runtimeConfig.ts`、`backend/cmd/server/main.go` |
| Terraform | #132 `issue-121` | `infra/*.tf`、`infra/README.md` |
| 認証 | #134 `issue-123` | `backend/internal/api/auth.go`、`front/app/routes/api-proxy.ts` |
| deploy / stop | #135 `issue-128` | `.github/workflows/deploy-app.yml`、`deploy-stop.yml` |
| 中継役・命令キュー | #136 `issue-125` | `home-relay/`、backend の `/api/relay/*` |
| デプロイ手順書 | #138 `issue-129`（宛先 `issue-121`） | `docs/DEPLOY.md` |

いずれも未マージ。**#134 は #131 の後、#135 は #132 の後、#138 は #132 の後、#136 は #134 の後**にマージする前提で読んだ。

## 2. 通しの点検結果

### 2.1 成立している部分

- **家 → クラウドの外向き通信だけ**で閉じている（recognition の `GO_API_URL`、中継役のポーリング）。
- **ブラウザの経路**: front が `/api/*` を中継するため、Cloud Run で front と backend が別の `*.run.app` でも Cookie が成立する（#134）。SSE も同じオリジン。
- **backend の保護**: `/api/*` はセッション、`/internal/detections` は `X-API-Key`、`/api/relay/*` は `X-Relay-Token`。`/healthz` と `/api/healthz` は公開（#134、#136）。
- **起動順**: DB（プライベート IP）→ backend（Direct VPC egress・起動プローブ `/healthz`）→ front（`BACKEND_PUBLIC_URL`）。Terraform の `depends_on` と deploy workflow の DB 起動待ちが対応している。
- **停止**: `gcloud sql instances patch --activation-policy=NEVER` + Cloud Run `--min-instances=0`（#135）。Terraform は `activation_policy` を管理しないため、停止後の `apply` で勝手に起動しない。
- **秘密**: Secret Manager は「器」だけを作り、値は Terraform/state/リポジトリに入れない（#132）。
- **静的検証**: 下記 §2.5 のとおり、#132 の Terraform と #135 の workflow は手元で検証が通る。

### 2.2 矛盾・抜け（公開前に直す必要があるもの）

| # | 症状 | 根拠 | 影響 / issue |
|---|---|---|---|
| A | **認証用の秘密が Cloud Run に渡っていない** | `infra/cloud_run.tf` の backend env は `DATABASE_URL`・`ALLOWED_ORIGINS`・`TUYA_DRY_RUN` のみ。`deploy-app.yml` も `--update-secrets "DATABASE_URL=..."` だけ | `ADMIN_PASSWORD` / `SESSION_SECRET` / `INTERNAL_API_KEY` / `AUTH_REQUIRED` が入らず、**backend は認証なしで公開される**（#134 の保護が効かない）→ #141 |
| B | **`admin-password` の秘密が無い** | `infra/variables.tf` の `secret_names` に `admin-password` が無い（`admin-session-secret` はある） | 画面ログインのパスワードを Secret Manager から渡せない → #143 |
| C | **`ALLOW_UNAUTHENTICATED` が front/backend 共通で、front 用の `roles/run.invoker` も無い** | `deploy-app.yml` は同じフラグで両サービスを公開/非公開にする。`infra/cloud_run.tf` に front 実行用 SA から backend への `roles/run.invoker` が無い | 片方だけ公開できない。front を公開して backend を閉じると、家の recognition・中継役が IAM トークンを持たず**届かなくなる**（#136 は `X-API-Key` / `X-Relay-Token` のみ）。front から非公開 backend を呼ぶ経路も未定義 → #142 |
| D | 夜間停止に「朝の自動起動」が無い（**#144 で対応済み**） | `deploy-stop.yml` に 07:00 JST（22:00 UTC）の起動を追加。DB を `ALWAYS` にして `RUNNABLE` を待ち、Cloud Run は min 0 のまま | 設計・費用の「8 時間停止（月 487 時間稼働）」の前提が成立する（概算・未確認） |
| E | **Secret Manager の名前と env 名の対応が未定義** | 秘密は `internal-api-key` / `relay-token` / `admin-session-secret`、コードは `INTERNAL_API_KEY` / `RELAY_TOKEN` / `SESSION_SECRET` | 手作業で取り違えやすい。deploy の `--set-secrets` を決める必要がある → #146 |
| F | **CI が infra / workflow / 中継役を検証しない** | `ci.yml` の 6 ジョブは backend・front・recognition・recognition-image・compose・micon。`terraform validate`・`actionlint`・`home-relay` の pytest が無い | 壊れた Terraform / workflow / 中継役がマージされても気づけない → #139 |
| G | **front の `VITE_API_BASE_URL` build arg が残っている** | `front/Dockerfile` の `ARG VITE_API_BASE_URL=...`。ブラウザはもう使わない（#134 で同一オリジン化） | 実害はないが、設定を変えても効かないと誤解しやすい（任意）→ #140 |
| H | **relay の backend API が未マージの #134 に依存** | #136 の PR は #134 の前の `issue-123` を基点にしており、`/api/relay` の追加と #134 の認証が同じ `handler.go` を触る | マージ順を誤ると競合。**#134 → #136** の順で取り込む（issue 不要） |
| I | **#138 のデプロイ手順に不整合がある** | `docs/DEPLOY.md` の `CLOUD_SQL_INSTANCE` は接続名（`PROJECT:REGION:INSTANCE`）だが、workflow は `gcloud sql instances describe` / `--instance` にインスタンス名を渡す。API 一覧に `billingbudgets.googleapis.com` が無い。認証後の `ALLOW_UNAUTHENTICATED=false` は家側の直接接続と矛盾（§2.4） | 初回の deploy / stop で失敗し得る。CLOUD_SQL_INSTANCE と billingbudgets は #138 の修正として実装係2へ依頼済み、認証後の公開設定は #141・#142 で扱う |

### 2.3 判断が必要な点（どちらかに決める）

1. **公開範囲**
   - 家の recognition・中継役は Cloud Run の IAM 認証を持たない。**front と backend の両方をネットワーク的に公開（`--allow-unauthenticated`）し、backend はアプリの鍵で守る**のが現状で唯一成立する構成（C）。
   - backend を非公開にするなら、front 用の実行 SA に `roles/run.invoker` を付けたうえで、家側の 2 つにも ID トークンを持たせる必要がある（現状は未実装。#142 の範囲）。
2. **朝の起動を自動化するか**（D）
   - 8 時間停止のため、07:00 JST の `start` を schedule に追加済み（#144。`production-nightly` を共用し、concurrency で停止と直列化）。
   - 手動のままなら、費用は 24/7（約 $10.2/月）で見積もる。

### 2.4 #138（`docs/DEPLOY.md`）との突き合わせ

| 箇所 | 内容 | 判定 |
|---|---|---|
| 準備 §2.6 | vars の `CLOUD_SQL_INSTANCE` に `terraform output cloud_sql_connection_name`（`PROJECT:REGION:INSTANCE`）を指定 | **不一致**。`deploy-app.yml` / `deploy-stop.yml` は `gcloud sql instances describe "${CLOUD_SQL_INSTANCE}"` と `--instance="${CLOUD_SQL_INSTANCE}"` に**インスタンス名**（`remo-trace-db`）を渡す。接続名を渡すと describe が失敗する → **#138 の修正として実装係2へ依頼済み** |
| 準備 §2.2 | API 有効化の一覧に `cloudbilling.googleapis.com` が無い | **抜け**。`google_billing_budget` の作成には Cloud Billing Budget API（`billingbudgets.googleapis.com`）の有効化が必要 → **#138 の修正として実装係2へ依頼済み** |
| 公開前 §5.4 | `ALLOW_UNAUTHENTICATED` を `false` にする、とだけ記載 | **矛盾**。1 つのフラグで front/backend 両方に効くため、`false` にするとブラウザも家側も届かない（C）→ **#141・#142 で扱う** |
| 初回 §3.2〜3.5 | 先行資源 → DB ユーザー・秘密の値 → 初回イメージ → 全体 apply の順 | **一致**。本文書の §3 も同じ順に直した |
| 認証の秘密 | `admin-session-secret` 等の名前はあるが、`admin-password` と env 名の対応は無い | #141 / #143 / #146 で扱う |

### 2.5 静的検証の再確認（2026-12-02）

- **#132 Terraform**: `issue-121` を一時ディレクトリへ展開し、`terraform init -backend=false` → `terraform fmt -check -recursive` → `terraform validate`。**すべて成功**（Terraform v1.9.8、`Success! The configuration is valid.`）。
- **#135 workflows**: `issue-128` の `.github/workflows` に `actionlint` v1.7.7 を実行。**指摘なし（exit 0）**。
- ただし、どちらも **CI には組み込まれていない**ため、今後も手元で確認する必要がある（#139）。

## 3. 軍曹がやること（順番）

### 準備（1 回だけ）

1. GCP プロジェクト・請求先を決め、必要な API を有効化する（`infra/README.md` の前提に加え、予算を使うなら `billingbudgets.googleapis.com` も。§2.4）。Terraform state 用のバケットを用意する。
2. `infra/terraform.tfvars` を作る（`terraform.tfvars.example` をコピー。**値はコミットしない**）。`billing_account` と予算額を入れる。
3. 公開範囲は §2.3 のとおり、**front と backend を Cloud Run で公開し、backend はアプリの鍵（`X-API-Key` / `X-Relay-Token` / セッション）で守る**。`ALLOW_UNAUTHENTICATED=true` を両サービスに使う（C の #142 が直るまではこの運用）。

### 最初の apply（段階的。#138 の §3 と同じ順）

4. **先行資源だけ apply**（Cloud Run はまだ作らない。Secret の値・イメージ・DB ユーザーが無いと起動できないため）:
   ```bash
   terraform apply \
     -target=google_artifact_registry_repository.images \
     -target=google_sql_database_instance.main \
     -target=google_sql_database.app \
     -target=google_secret_manager_secret.this
   ```
   （ネットワークと VPC ピアリングは DB 作成の依存として作られる。`infra/README.md` の手順に従う）
5. **DB ユーザーを作る**: `terraform output -raw cloud_sql_private_ip` で IP を確認し、`gcloud sql users create remo_trace --instance=remo-trace-db --password='...'`。
6. **秘密の値を入れる**（`database-url` は `postgres://USER:PASSWORD@PRIVATE_IP:5432/remo_trace?sslmode=require`）:
   - `admin-password`（#143 で器を追加後。画面ログインのパスワード）
   - `admin-session-secret`（16 文字以上）
   - `internal-api-key`（recognition と共有）
   - `relay-token`（中継役と共有）
   - 必要なら `tuya-access-id` / `tuya-secret-key`
7. **初回イメージを push**（`terraform output -raw artifact_repository` のリポジトリへ `backend` / `front` の `latest`）。
8. **全体を apply**（Secret の版・イメージ・DB ユーザーがそろってから Cloud Run を作る）。`/healthz` の起動プローブは DB 疎通を含むため、この順でないと失敗する。
9. front の URL を `allowed_origins` に入れて再 apply（#134 の同一オリジン中継では CORS は必須ではないが、backend を直接叩く確認用に残してよい）。

### 公開

10. GitHub の environment `production`（承認あり）と `production-nightly`（承認なし）、および vars を設定する（一覧は `deploy-app.yml` の先頭コメント。`CLOUD_SQL_INSTANCE` は**インスタンス名** `remo-trace-db` を入れる。§2.4）。
11. **A〜D の修正（#141 / #143 / #142 / #144）をマージしてから** deploy する。このままだと backend が認証なしで公開される。
12. `deploy-app` を手動実行（承認）。front の URL と backend の URL を控える。
13. 確認:
    - `front/healthz` が 200、`front/api/healthz` が 200。
    - front の URL を開くとログイン画面。ログイン → ダッシュボード → 操作ログが流れる。
    - 未ログインで `front/api/cameras` が 401。
    - 家の recognition を `GO_API_URL=https://<backend>/internal/detections`、`GO_API_KEY=<internal-api-key>` で起動し、検出が届く（backend は公開・鍵で認証）。
    - 中継役を `CLOUD_API_URL=https://<backend>`、`RELAY_TOKEN=<relay-token>` で起動し、赤外線が動く。
14. 夜間運用: 23:00 JST の停止と 07:00 JST の起動（#144）が `production-nightly` で動く。8 時間停止の前提（月 約 487 時間稼働）は概算・未確認。手動運用に切り替える場合は schedule を無効化する。

### 終了・後片付け

15. デモ後は `deploy-stop` の `stop`（DB 停止・min 0）。データは残る。
16. 完全に消す場合は Cloud Run サービス削除 → Cloud SQL 削除 → 予算・WIF の後片付け（Terraform の `deletion_protection` を false にして `destroy`）。

## 4. 未解決（コードは変えず、issue で起票係へ）

- **#141**: Cloud Run に認証用の秘密が渡っていない（A）。**公開前に必須**。
- **#143**: `admin-password` の Secret 定義が無い（B）。**公開前に必須**。
- **#142**: front/backend の公開フラグが共通・`roles/run.invoker` が無い（C）。**公開前に必須**。
- **#144**: 夜間停止に朝の自動起動が無い（D）。→ 07:00 JST の起動を追加済み。
- **#146**: Secret 名と環境変数名の対応表が無い（E）。
- **#139**: CI が Terraform・deploy workflow・home-relay を検証しない（F）。
- **#140**: 未使用の `VITE_API_BASE_URL` build arg（G、任意）。
- **#138 の指摘（I）**: `CLOUD_SQL_INSTANCE` の値と `billingbudgets.googleapis.com` は #138 の修正として実装係2へ依頼済み。認証後の公開設定は #141・#142 で扱う。新規 issue は作らない。
- **#136 のマージ順**（H）: #134 → #136。issue ではなくマージ手順で担保する。

## 5. 秘密が無いことの確認

- `git ls-files` に `.env`・`*.tfvars`・`tfstate` は無い。
- リポジトリ全体を秘密のパターン（秘密鍵、`AIza...`、`ghp_...`、`sk-...`）で検索し、該当なし。
- `docker-compose.yml` の `remo_trace_dev` / `dev-mock-ir-key` はローカル専用の固定値で、本番では使わない（ファイル冒頭に明記済み）。
- 実値のパスワード・トークン・API キーは、この文書にも PR にも書いていない。

## 6. 未確認

- 実際の GCP プロジェクトでの `terraform plan/apply`、Cloud Run・Cloud SQL の起動と疎通（静的検証のみで、CLI は実行していない）。
- asia-northeast1 の Cloud SQL 実単価、Cloud Run の egress、バックアップ使用量。
- 認証付き backend を中継する構成（front の実行用 SA に `roles/run.invoker`）での ID トークン取得。
- 実機 ESP32・実カメラ・実 Tuya での動作。
- #132〜#138 の最終マージ後の差分（マージ後に再点検する）。

## 7. v2 でやらないこと

- クラウドから家への inbound 接続（ポート開放・VPN・トンネル）。
- カメラ映像のクラウド送信・保存。
- 複数ユーザー・権限管理（ログインは 1 つの共有パスワード）。
- マルチリージョン・HA 構成。
- 実認証情報のリポジトリ保管、Terraform での秘密の値の管理。
