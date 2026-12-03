# v2 クラウド公開の総点検（2026-12-03 時点）

v2 の各 PR を突き合わせ、**このままでは公開時にどこで詰まるか**、**軍曹が何をどの順で行うか**を 1 枚にまとめる。設計は [cloud-architecture.md](./cloud-architecture.md)。

`docs/DEPLOY.md` は #129（PR #138）でマージ済み。突き合わせ結果は §2.4 に記載する。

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

これらは 2026-12-03 時点で main にマージ済み（依存順に取り込み済み）。

## 2. 通しの点検結果

### 2.1 成立している部分

- **家 → クラウドの外向き通信だけ**で閉じている（recognition の `GO_API_URL`、中継役のポーリング）。
- **ブラウザの経路**: front が `/api/*` を中継するため、Cloud Run で front と backend が別の `*.run.app` でも Cookie が成立する（#134）。SSE も同じオリジン。
- **backend の保護**: `/api/*` はセッション、`/internal/detections` は `X-API-Key`、`/api/relay/*` は `X-Relay-Token`。`/healthz` と `/api/healthz` は公開（#134、#136）。
- **起動順**: DB（プライベート IP）→ backend（Direct VPC egress・起動プローブ `/healthz`）→ front（`BACKEND_PUBLIC_URL`）。Terraform の `depends_on` と deploy workflow の DB 起動待ちが対応している。
- **停止**: `gcloud sql instances patch --activation-policy=NEVER` + Cloud Run `--min-instances=0`（#135）。Terraform は `activation_policy` を管理しないため、停止後の `apply` で勝手に起動しない。
- **秘密**: Secret Manager は「器」だけを作り、値は Terraform/state/リポジトリに入れない（#132）。
- **静的検証**: 下記 §2.5 のとおり、#132 の Terraform と #135 の workflow は手元で検証が通る。

### 2.2 解消済みの指摘（2026-12-03）

2026-12-02 時点の A〜I は、次の変更で解消済み。

| # | 指摘 | 解消 |
|---|---|---|
| A | 認証用の秘密が Cloud Run に渡っていない | #149 で `ADMIN_PASSWORD` / `SESSION_SECRET` / `INTERNAL_API_KEY` / `RELAY_TOKEN` / `AUTH_REQUIRED` を配線 |
| B | `admin-password` の秘密が無い | #143/#149 で `secret_names` に追加し、Cloud Run と deploy に配線 |
| C | `ALLOW_UNAUTHENTICATED` が front/backend 共通 | #161/#162 で `front_allow_unauthenticated` / `backend_allow_unauthenticated`（GitHub vars も `FRONT_` / `BACKEND_`）に分離。現在の運用は両方 `true`（backend はアプリ鍵） |
| D | 夜間停止に朝の自動起動が無い | #144 で 07:00 JST の起動を追加したが、#242 で朝の自動起動を廃止（手動 start） |
| E | Secret 名と env 名の対応が未定義 | #146 で `infra/README.md` に対応表（infra を正、DEPLOY はリンク） |
| F | CI が infra / workflow / 中継役を検証しない | CI に `terraform`・`actionlint`・`home-relay`・`prod-like` を追加済み |
| G | 未使用の `VITE_API_BASE_URL` build arg | #126 で削除済み |
| H | 中継役 API が #134 に依存 | #134 → #136 の順でマージ済み |
| I | #138 の `CLOUD_SQL_INSTANCE` / billingbudgets の不整合 | #138 の修正でインスタンス名と `billingbudgets.googleapis.com` を反映済み |

### 2.3 決定済みの運用

1. **公開範囲**: front と backend の両方を Cloud Run で公開する。front はアプリのログインを必須にし、backend は `X-API-Key`（検出イベント）・`X-Relay-Token`（中継役）・セッション（管理 API）で守る。家の recognition・中継役は IAM トークンを持たないため、この構成が現状で成立する。
   - backend を非公開にする場合は、front 用の実行 SA に `roles/run.invoker` を付け、家側にも ID トークンを持たせる必要がある（現状は未実装で、今回の運用では使わない）。
   - 公開フラグは Terraform の `front_allow_unauthenticated` / `backend_allow_unauthenticated` と GitHub vars の `FRONT_ALLOW_UNAUTHENTICATED` / `BACKEND_ALLOW_UNAUTHENTICATED` を同じ値に揃える。
2. **起動**: 朝の自動起動は行わない（#242）。夜間停止のあとは、使うときに手動の `start`（Start / Stop app）または deploy で再開する。費用は停止時間次第で、8 時間停止（月 約 487 時間稼働）は試算の一例（概算・未確認）。

### 2.4 #138（`docs/DEPLOY.md`）との突き合わせ（2026-12-03 再確認）

| 箇所 | 内容 | 判定 |
|---|---|---|
| 準備 §2.6 | vars の `CLOUD_SQL_INSTANCE` | **一致**。`deploy-app.yml` / `deploy-stop.yml` が受け取るインスタンス名（`remo-trace-db`）に修正済み |
| 準備 §2.2 | API 有効化の一覧 | **一致**。`billingbudgets.googleapis.com` を追加済み |
| 公開前 §5.4 | 公開フラグと認証確認 | **一致**。`FRONT_` / `BACKEND_ALLOW_UNAUTHENTICATED` を両方 `true` にし、backend はアプリ鍵、front はログインで守る手順に更新済み |
| 初回 §3.2〜3.5 | 先行資源 → DB ユーザー・秘密の値 → 初回イメージ → 全体 apply の順 | **一致**。本文書の §3 も同じ順に直した |
| 認証の秘密 | `admin-password` と env 名の対応 | **一致**。`admin-password` を含む7件を配線し、対応表は `infra/README.md` を正とする（#146） |

### 2.5 静的検証（2026-12-03）

- CI に `terraform`（fmt / validate）・`actionlint`・`home-relay`（pytest）・`prod-like`（認証ありの起動検証）が入り、main でも成功している（#139）。
- 手元でも Terraform 1.9.8 の `fmt -check` / `validate` と actionlint を確認済み。

## 3. 軍曹がやること（順番）

### 準備（1 回だけ）

1. GCP プロジェクト・請求先を決め、必要な API を有効化する（`infra/README.md` の前提に加え、予算を使うなら `billingbudgets.googleapis.com` も。§2.4）。Terraform state 用のバケットを用意する。
2. `infra/terraform.tfvars` を作る（`terraform.tfvars.example` をコピー。**値はコミットしない**）。`billing_account` と予算額を入れる。
3. 公開範囲は §2.3 のとおり、**front と backend を Cloud Run で公開し、backend はアプリの鍵（`X-API-Key` / `X-Relay-Token` / セッション）で守る**。Terraform の `front_allow_unauthenticated` / `backend_allow_unauthenticated` と GitHub vars の `FRONT_ALLOW_UNAUTHENTICATED` / `BACKEND_ALLOW_UNAUTHENTICATED` を両方 `true` に揃える。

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
11. 秘密の版・イメージ・公開フラグ（`FRONT_` / `BACKEND_ALLOW_UNAUTHENTICATED` を両方 `true`）が揃ってから `deploy-app` を実行する。認証用の秘密は #149 で配線済みで、backend はアプリ鍵で守られる。
12. `deploy-app` を手動実行（承認）。front の URL と backend の URL を控える。
13. 確認:
    - `front/healthz` が 200、`front/api/healthz` が 200。
    - front の URL を開くとログイン画面。ログイン → ダッシュボード → 操作ログが流れる。
    - 未ログインで `front/api/cameras` が 401。
    - 家の recognition を `GO_API_URL=https://<backend>/internal/detections`、`GO_API_KEY=<internal-api-key>` で起動し、検出が届く（backend は公開・鍵で認証）。
    - 中継役を `CLOUD_API_URL=https://<backend>`、`RELAY_TOKEN=<relay-token>` で起動し、赤外線が動く。
14. 夜間運用: 23:00 JST の停止が `production-nightly` で動く。朝の自動起動は無く（#242）、再開は手動の `start`（Start / Stop app）または deploy による。8 時間停止の前提（月 約 487 時間稼働）は試算の一例で、概算・未確認。nightly を止める場合は schedule を外す（手動 start / stop は残す）。

### 終了・後片付け

15. デモ後は `deploy-stop` の `stop`（DB 停止・min 0）。データは残る。
16. 完全に消す場合は Cloud Run サービス削除 → Cloud SQL 削除 → 予算・WIF の後片付け（Terraform の `deletion_protection` を false にして `destroy`）。

## 4. 残りの確認事項

2026-12-03 時点で、#141・#142・#143・#144・#146・#139・#140 は解消済み（§2.2）。残るのは実環境での確認。

- **実 apply / deploy / stop / start**: 軍曹が実行するまで未確認。実行後は `docs/DEPLOY.md` §5.4 とスモークテスト（§5.5）で確認する。
- **Cloud SQL（Direct VPC egress・プライベート IP）への実接続**: Terraform の `validate` までで、実接続は未確認。
- **Secret Manager の参照**: 秘密の版を入れたうえでの Cloud Run 起動は未確認。
- **Tuya 実機・実 API**: `TUYA_DRY_RUN=false` の実機モードは未確認。
- **費用**: 東京リージョンの実単価と夜間停止の実績は未確認（`docs/cloud-architecture.md` §8 の概算）。
