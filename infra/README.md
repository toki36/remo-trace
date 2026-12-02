# infra（Terraform）

v2（クラウド準備）の GCP 資源を再現するための Terraform。担当が行うのはファイル作成と `terraform fmt` / `validate` までで、`plan` / `apply` は軍曹が行う。

設計は `docs/cloud-architecture.md`（#120）、実行時設定は #126 に合わせている。認証（#123）の秘密名が変わったら `variables.tf` の `secret_names` を差し替える。

## 作成される資源

| ファイル | 資源 |
|---|---|
| `artifact_registry.tf` | Artifact Registry の Docker リポジトリ（直近 5 世代を保持） |
| `network.tf` | Cloud SQL 用の VPC・サブネット・プライベートサービス接続（プライベート IP 用） |
| `sql.tf` | Cloud SQL for PostgreSQL 16（`db-f1-micro`・SSD 10GB・単一ゾーン・自動バックアップ）とデータベース |
| `secrets.tf` | Secret Manager の秘密の「器」（`database-url` など。値は入れない） |
| `cloud_run.tf` | Cloud Run の front / backend、実行用サービスアカウント、起動プローブ（`/healthz`）、公開設定 |
| `budget.tf` | 月額予算と通知（金額・しきい値は変数） |
| `wif.tf` | GitHub Actions 用の Workload Identity Federation、deploy 用サービスアカウントと最小権限 |

- front の `BACKEND_PUBLIC_URL` は backend の Cloud Run URL を参照する。
- backend の `DATABASE_URL` は Secret Manager の `database-url`（`latest`）を参照する。
- backend は SSE を切らないよう、Cloud Run のリクエスト上限を `3600s` にしている。

## 軍曹が手で用意するもの

Terraform は次を作らない（担当の禁止事項）。

1. **GCP プロジェクト**と**請求アカウント**（予算はこの請求アカウントに紐づく）。
2. **API の有効化**（例）:
   - `run.googleapis.com`
   - `sqladmin.googleapis.com`
   - `artifactregistry.googleapis.com`
   - `secretmanager.googleapis.com`
   - `cloudbilling.googleapis.com`（予算）
   - `servicenetworking.googleapis.com`（Cloud SQL のプライベート IP）
   - `compute.googleapis.com`
   - `iam.googleapis.com` / `iamcredentials.googleapis.com`
   - `cloudresourcemanager.googleapis.com`
3. **Terraform state 用の GCS バケット**（任意。使う場合は `versions.tf` の `backend "gcs"` を有効にする）。state はコミットしない。
4. **DB ユーザーとパスワード**。例:
   - `gcloud sql users create remo_trace --instance=remo-trace-db --password='...'`
   - 接続 URL を作り、`database-url` に登録する（値はチャット・リポジトリに書かない）。
5. **秘密の値**（器は Terraform が作る）。`gcloud secrets versions add <name> --data-file=-` などで入れる。
   - `database-url`（Cloud SQL の URL。例: `postgres://USER:PASSWORD@/DBNAME?host=/cloudsql/PROJECT:REGION:INSTANCE`）
   - `internal-api-key` / `relay-token` / `admin-session-secret` / `tuya-access-id` / `tuya-secret-key`（#123 の実装に合わせる）
6. **GitHub リポジトリの設定**（deploy workflow 側）
   - 変数: `GCP_PROJECT_ID`、`GCP_REGION`、`ARTIFACT_REPOSITORY`（`terraform output artifact_repository`）
   - 変数: `WIF_PROVIDER`（`terraform output workload_identity_provider`）、`DEPLOY_SERVICE_ACCOUNT`（`terraform output deploy_service_account_email`）
   - 秘密は使わない（WIF）。

## 手順（軍曹）

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars   # project_id / billing_account を書く
terraform init
terraform fmt -check
terraform validate
```

秘密の器を先に作り、値を入れてから全体を apply する（Cloud Run が `database-url` の `latest` を参照するため）。

```bash
terraform apply -target=google_secret_manager_secret.this   # 器だけ作る
# 上の「軍曹が手で用意するもの」4・5 を実行
terraform plan    # 差分を確認（担当は実行しない）
terraform apply   # 軍曹が実行
```

apply 後に `terraform output front_url` を確認し、`allowed_origins` に front の URL を入れて再 apply すると CORS が通る。

## 予算

- `budget_amount_usd`（既定 20 USD）と `budget_threshold_percents`（既定 50% / 90% / 100%）を変数で指定する。
- 通知は請求管理者に届く（Pub/Sub は使わない）。メール配信を追加したい場合は別 issue。

## 注意・未確認

- このリポジトリでは `validate` までしか実行していない。実際の `plan` / `apply`、Cloud Run から Cloud SQL（プライベート IP）への実接続、Secret Manager の参照、予算通知の到達は未確認。
- Cloud Run からプライベート IP の Cloud SQL へ接続するには、Cloud SQL 接続設定に加えて VPC 接続の設定が必要になる場合がある（deploy workflow 側で確認）。
- 認証（#123）で backend を非公開にする場合、`cloud_run_allow_unauthenticated` を `false` にし、呼び出し元の権限を別途設定する。
- `deletion_protection` は既定 `true`。停止は Cloud SQL の停止で行い、削除はしない想定。
