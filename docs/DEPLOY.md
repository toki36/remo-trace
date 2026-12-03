# クラウド（GCP）の準備と deploy / stop

軍曹が Google Cloud に準備をしたあと、GitHub Actions から deploy / stop するまでの手順書。

- 設計・費用の根拠は `docs/cloud-architecture.md`（#120）を参照する。
- 資源の定義は `infra/`（#121）、ワークフローは `.github/workflows/deploy-app.yml` と `deploy-stop.yml`（#128）。
- 秘密の値（パスワード・鍵・URL の一部）は、この文書・リポジトリ・チャットに書かない。

> この文書の手順は実際のクラウドで未確認の部分がある（末尾の「未確認」を参照）。

## 1. 構成

| 場所 | 資源 |
|---|---|
| Cloud Run | `remo-trace-front`（React Router の SSR）、`remo-trace-backend`（Go API） |
| Cloud SQL | PostgreSQL 16（インスタンス `remo-trace-db`、DB `remo_trace`） |
| Artifact Registry | Docker リポジトリ `remo-trace`（イメージは `front` / `backend`） |
| Secret Manager | `database-url`、`internal-api-key`、`relay-token`、`admin-session-secret`、`admin-password`、`tuya-access-id`、`tuya-secret-key` |
| Workload Identity Federation | 配備用 `github` プール / `github-oidc`、停止用 `github-stop` プール / `github-oidc-stop` |
| サービスアカウント | 配備 `github-deploy`、停止 `github-stop`、実行 `remo-trace-runtime` |

認識・カメラ・赤外線は家に残る（クラウドから家へ接続しない）。画面と API は Cloud Run、DB は Cloud SQL、イメージは Artifact Registry、秘密は Secret Manager に置く。

## 2. 軍曹が用意するもの

1. **GCP プロジェクト**と**請求アカウント**。
2. **API の有効化**（`gcloud services enable` などで有効にする）
   - `run.googleapis.com`
   - `sqladmin.googleapis.com`
   - `artifactregistry.googleapis.com`
   - `secretmanager.googleapis.com`
   - `cloudbilling.googleapis.com`
   - `billingbudgets.googleapis.com`（予算通知）
   - `servicenetworking.googleapis.com`
   - `compute.googleapis.com`
   - `iam.googleapis.com` / `iamcredentials.googleapis.com`
   - `cloudresourcemanager.googleapis.com`
3. **Terraform state の置き場（GCS バケット。初回に必須）**: ローカルの state は Cloud Shell のリセットで失われるため、初回から GCS に置く（`infra/versions.tf` で `backend "gcs"` を有効済み）。state はコミットしない。バケットは state 専用にし、公開アクセスを禁止する。
   ```bash
   gsutil mb -l asia-northeast1 -b on gs://YOUR_PROJECT_ID-remo-trace-tfstate
   gsutil versioning set on gs://YOUR_PROJECT_ID-remo-trace-tfstate
   gsutil iam ch -d allUsers -d allAuthenticatedUsers gs://YOUR_PROJECT_ID-remo-trace-tfstate
   ```
   `infra/backend.hcl.example` をコピーして `infra/backend.hcl` を作り、`bucket` を自分のバケット名に書き換える（`backend.hcl` はコミットしない）。
4. **Terraform の変数**: `infra/terraform.tfvars`（`project_id`、`billing_account`、`budget_currency_code` など）。`terraform.tfvars` はコミットしない。
5. **GitHub の environment と承認者**（必須）
   - `production`: 承認者（Required reviewers）を軍曹にする。**手動の deploy / stop / start はこの environment を使う**ため、承認なしでは実行されない。
   - `production-nightly`: 承認者を設定しない（夜間の自動停止用。承認を待つと止まらないため）。
   - 設定: GitHub の Settings → Environments → `production` → Required reviewers に軍曹を追加。Deploy / Stop の各ジョブが `environment: production` で動くことを確認する。
   - 夜間の自動停止は `production-nightly` を使う（`deploy-stop.yml` の `stop-nightly`）。
6. **GitHub の変数（vars）**

   | 変数 | 値 |
   |---|---|
   | `GCP_PROJECT_ID` | プロジェクト ID |
   | `GCP_REGION` | `asia-northeast1` など |
   | `ARTIFACT_REPOSITORY` | `terraform output artifact_repository` |
   | `WIF_PROVIDER` | `terraform output workload_identity_provider`（配備用） |
   | `DEPLOY_SERVICE_ACCOUNT` | `terraform output deploy_service_account_email` |
   | `STOP_WIF_PROVIDER` | `terraform output stop_workload_identity_provider`（停止用） |
   | `STOP_SERVICE_ACCOUNT` | `terraform output stop_service_account_email` |
   | `RUNTIME_SERVICE_ACCOUNT` | 実行用 SA のメール（`remo-trace-runtime@...`） |
   | `CLOUD_SQL_INSTANCE` | インスタンス名 `remo-trace-db`（`gcloud sql instances patch/describe` が受け取る名前。接続名 `project:region:instance` ではない） |
   | `BACKEND_SERVICE_NAME` | `remo-trace-backend` |
   | `FRONT_SERVICE_NAME` | `remo-trace-front` |
   | `TUYA_DRY_RUN` | `true`（実機を使うときだけ `false`） |
   | `ALLOW_UNAUTHENTICATED` | `false` のまま（公開は #141 / #142 の解決後。#123 と合わせて確定する） |

   秘密（GitHub secrets）は使わない。認証は WIF で行う。

   WIF / サービスアカウントの値は Terraform の全体 apply 後にしか存在しない。**全体 apply（§3.5）→ 変数の登録（§3.6）→ 初回 deploy（§3.8）**の順に進める。

   **配備用と停止用は別の認証主体**にする。停止（手動 stop/start・夜間）は `STOP_WIF_PROVIDER`（`terraform output stop_workload_identity_provider`）と `STOP_SERVICE_ACCOUNT`（`terraform output stop_service_account_email`、SA `github-stop`）を使い、配備用の `WIF_PROVIDER` / `DEPLOY_SERVICE_ACCOUNT` は使わない。Terraform ではプール自体も分かれている（`github` / `github-stop`）。

## 3. 初回セットアップ

以下は `infra/` で行う。

### 3.1 Terraform の確認

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars   # 値を書く（コミットしない）
cp backend.hcl.example backend.hcl             # bucket を自分の state バケット名に書き換える
terraform init -backend-config=backend.hcl     # GCS の state を使う（-backend-config は必須）
terraform fmt -check
terraform validate
```

### 3.2 先行する資源を作る

Cloud Run はイメージと Secret の値が無いと起動できないため、先に DB・レジストリ・Secret の器を作る。

```bash
terraform apply \
  -target=google_artifact_registry_repository.images \
  -target=google_sql_database_instance.main \
  -target=google_sql_database.app \
  -target=google_secret_manager_secret.this
```

### 3.3 DB ユーザーと秘密の値

```bash
terraform output -raw cloud_sql_private_ip
```

DB ユーザーを作る（パスワードはチャット・リポジトリに書かない）。

```bash
gcloud sql users create remo_trace --instance=remo-trace-db --password='...'
```

Secret Manager に値を入れる前に、#149（issue-141）の変更と「1. 先行する資源だけを作る」の `-target` apply で秘密の「器」（`admin-password` を含む）が作成済みであること。`database-url` はプライベート IP への TCP 接続で、TLS を必須にする（Cloud SQL 側も `ENCRYPTED_ONLY`）。

```text
postgres://USER:PASSWORD@PRIVATE_IP:5432/remo_trace?sslmode=require
```

```bash
gcloud secrets versions add database-url --data-file=-
gcloud secrets versions add internal-api-key --data-file=-
gcloud secrets versions add relay-token --data-file=-
gcloud secrets versions add admin-session-secret --data-file=-
gcloud secrets versions add admin-password --data-file=-
# 実機の Tuya を使う場合だけ（TUYA_DRY_RUN=false）。dry-run では登録不要
gcloud secrets versions add tuya-access-id --data-file=-
gcloud secrets versions add tuya-secret-key --data-file=-
```

確認: `gcloud secrets versions list database-url` に有効な版があること。

#### Secret 名 → 環境変数 → サービスの対応

対応表は `infra/README.md` の「秘密名と環境変数の対応」を正とする（ここには重複して置かない）。`deploy-app.yml` の `--update-secrets`（dry-run では `--remove-secrets`）と Terraform の `secret_names` も同じ表に合わせる。

- backend に渡す秘密は、通常は `database-url`・`admin-password`・`admin-session-secret`・`internal-api-key`・`relay-token` の5件。`TUYA_DRY_RUN=false` の実機モードのときだけ `tuya-access-id`・`tuya-secret-key` を加えた7件になる（#141/#149/#160）。
- dry-run（既定）では Tuya の秘密を参照しないため、値の版を登録していなくても起動できる。実機モードから dry-run に戻すと、deploy が `--remove-secrets` で Tuya の参照を外す。
- `TUYA_REGION` と `TUYA_DRY_RUN` は通常の env で渡す。`TUYA_DRY_RUN` は backend と同じ真偽値（true/false/1/0/t/f など）を受け付け、それ以外は deploy が早期に失敗する。
- recognition は家側で `GO_API_KEY`、home-relay は `RELAY_TOKEN` に同じ値を設定する（Secret Manager を直接は読まない）。


### 3.4 初回イメージの push

Cloud Run は作成時にイメージが必要なので、先に Artifact Registry へ置く。

```bash
REPO="$(terraform output -raw artifact_repository)"
gcloud auth configure-docker "${REPO%%/*}"
docker build -t "${REPO}/backend:latest" ../backend
docker push "${REPO}/backend:latest"
docker build -t "${REPO}/front:latest" ../front
docker push "${REPO}/front:latest"
```

### 3.5 全体を apply

Secret の値・イメージ・実行用 SA の権限がそろってから作る。

```bash
terraform plan     # 差分を見る
terraform apply
```

### 3.6 GitHub の変数を登録する

全体 apply の後、次の値を取得して GitHub の Actions 変数に登録する（§2 の表）。初回 deploy の前に必ず終える。

```bash
terraform output artifact_repository
terraform output workload_identity_provider          # WIF_PROVIDER（配備用）
terraform output deploy_service_account_email        # DEPLOY_SERVICE_ACCOUNT
terraform output stop_workload_identity_provider     # STOP_WIF_PROVIDER（停止用）
terraform output stop_service_account_email          # STOP_SERVICE_ACCOUNT
terraform output cloud_sql_connection_name
```

`RUNTIME_SERVICE_ACCOUNT` は実行用 SA のメール（`remo-trace-runtime@...`）を入れる。`CLOUD_SQL_INSTANCE` は接続名ではなくインスタンス名 `remo-trace-db`。

### 3.7 front の URL を CORS に入れる

```bash
terraform output front_url
```

`terraform.tfvars` の `allowed_origins` に front の URL を入れて再 apply する。

```bash
terraform apply
```

### 3.8 初回 deploy

GitHub の Actions → **Deploy app** → Run workflow（`environment: production` の承認が必要）。

確認:

```bash
gcloud run services describe remo-trace-backend --region asia-northeast1 \
  --format='value(status.url)'
gcloud run services describe remo-trace-front --region asia-northeast1 \
  --format='value(status.url)'
```

非公開（`ALLOW_UNAUTHENTICATED=false`）の Cloud Run は、認証なしの `curl` では 403 になる。呼び出し権限のあるアカウントで、認証付きのプロキシか ID トークンを使う。

端末を分けて、プロキシの起動と確認を順に行う。

```bash
# 端末1: プロキシを起動する（「Listening on ...」が出るまでそのままにする）
gcloud run services proxy remo-trace-backend --region asia-northeast1 --port 18081
```

```bash
# 端末1（別ウィンドウ）: front のプロキシも起動する
gcloud run services proxy remo-trace-front --region asia-northeast1 --port 18080
```

```bash
# 端末2: 端末1に「Listening on ...」が出たことを確認してから、
# 1つずつ実行する。-f と --max-time により、503 や無応答は失敗（非0）になる。
curl --max-time 10 -fsS http://127.0.0.1:18081/healthz
curl --max-time 10 -fsS http://127.0.0.1:18080/healthz
```

2つとも成功（`{"status":"ok"}`）するまで確認する。終わったら端末1のプロキシを Ctrl+C で止める。

または ID トークンを付ける（audience が必要な場合は `gcloud auth print-identity-token --audiences=<URL>`）。

```bash
TOKEN="$(gcloud auth print-identity-token)"
curl -fsS -H "Authorization: Bearer ${TOKEN}" "<URL>/healthz"
```

画面の確認は、認証が入るまで**一般公開しない**（`ALLOW_UNAUTHENTICATED=false` のまま）。軍曹の手元から IAM で許可したうえで確認する（例: `gcloud run services proxy remo-trace-front --region asia-northeast1`）。公開の手順は #141 / #142 の解決後に確定する。

## 4. 日常の deploy

1. GitHub の Actions → **Deploy app** → Run workflow。
2. `image_tag` は空でよい（この実行のコミット SHA がタグになる）。タグは「今回ビルドしたイメージの名前」で、過去のイメージを指すものではない（旧版へ戻すのは §7.1 のリビジョン切り替え）。
3. `production` の承認を押す。
4. 完了後、Actions の Summary に front / backend の URL が出る。`/healthz` と画面は §3.8 と同じ認証付きの方法（プロキシまたは ID トークン）で確認する。

deploy は次を行う。

- backend / front のイメージをビルドして Artifact Registry へ push。
- Cloud SQL が停止中（`settings.activationPolicy=NEVER`）なら起動し、`RUNNABLE` になるまで待つ。
- backend を更新（DB URL は Secret、CORS は front の URL）。front を更新（API の URL は実行時の環境変数）。
- 最後に backend の `ALLOWED_ORIGINS` を front の URL に合わせる。

## 5. 停止と再開

### 5.1 手動 stop

Actions → **Stop app** → Run workflow → `action: stop` → `production` の承認。

- Cloud SQL を停止する（`activationPolicy=NEVER`）。
- Cloud Run を最小 0 にする（サービスは残す）。

### 5.2 夜間の自動停止

毎日 **23:00 JST**（cron は UTC で `0 14 * * *`）に `production-nightly`（承認なし）で停止する。止めない日は workflow を無効化する。

### 5.3 再開

1. Actions → **Stop app** → `action: start`（DB だけ起動）。
2. **Deploy app** を実行（停止したままでも deploy が DB を起動して待つ）。

### 5.4 公開前に確認する認証（#123 / #141 / #142）

**この文書の手順のまま公開しない。** 次の2件が未解決のため、公開・認証の手順は解決後に確定する。

- #141: Cloud Run に認証用の秘密が渡っていない。
- #142: 公開フラグが front / backend で共通になっている。

現時点の既定は非公開（`ALLOW_UNAUTHENTICATED=false`）で、公開を前提とした確認はしない。解決後に、次のチェックリストを満たすことを確認する。

- [ ] front を公開する場合もアプリのログインが必須で、backend は未認証で呼べない（#142 の分離後）。
- [ ] 画面のログインが有効（未ログインで管理 API を叩くと 401/403 になる）。
- [ ] 認識イベント送信の鍵（`internal-api-key`）を Secret Manager に入れ、家の recognition の設定（`GO_API_URL` と鍵）に反映した。
- [ ] 中継役の `relay-token` を Secret Manager に入れ、中継役に渡した。
- [ ] `admin-session-secret` を設定した。
- [ ] #123 で環境変数名・秘密名が変わった場合は、`infra/variables.tf` の `secret_names` と Cloud Run の参照を合わせて再 apply した。

認証の具体的な確認手順は #123 の成果物に従う（この文書作成時点では未実装・未確認）。

### 5.5 配備後のスモークテスト（1コマンド）

配備直後に、front / backend の `/healthz`、front 経由のログイン・管理 API 401・操作ログ、操作を起こさない試験イベントの受理と記録をまとめて確認できます。結果は OK / NG / 未確認 の表で表示され、NG があれば終了コード 1 になります。使い方の詳細は `scripts/smoke/README.md`。

```bash
# 端末1・端末2（Cloud Run を一般公開していない場合）。Listening を確認してから次へ
gcloud run services proxy remo-trace-front --region asia-northeast1 --port 8081
gcloud run services proxy remo-trace-backend --region asia-northeast1 --port 8082

# 端末3: 値は SMOKE_* 環境変数から読ませる（コマンドラインに実値を書かない）
export SMOKE_ADMIN_PASSWORD
export SMOKE_INTERNAL_API_KEY
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:8081 \
  --backend-url http://127.0.0.1:8082
```

- ログイン・管理 API・操作ログはブラウザと同じ **front 経由**で確認します（front の proxy が壊れていれば NG）。
- 外部 URL は HTTPS のみ受け付けます（localhost / 127.0.0.1 だけ HTTP 可）。`--id-token` は front にだけ付け、backend へは転送しません。
- ローカルの compose でも同じコマンドで実行できます（`--front-url http://127.0.0.1:5173 --backend-url http://127.0.0.1:8080`）。認証が無効なローカルは、意図した検証として `--allow-auth-disabled` を付けた場合だけ「未確認」になります。付けない場合は NG です。認証が有効なのに `SMOKE_ADMIN_PASSWORD` が無い場合も NG です。
- 検出イベントは未登録のカメラ・モーション（`smoke-test-camera` / `SMOKE_TEST_UNBOUND`）で送り、実在する紐付けを動かしません（rejected + FAILED ログのみ）。
- `--stop-start` を付けた場合だけ、Cloud SQL の停止→起動と healthz の復帰も確認します。**DB が一時停止し課金・利用に影響する**ため、軍曹が明示した場合だけ実行してください（担当は実行しません）。停止は `activation-policy=NEVER`（Cloud SQL は停止しても `RUNNABLE` を返すため `settings.activationPolicy` で判定）、起動は `ALWAYS` です。停止中に backend の healthz が 503 かつ本文が `storage is unavailable` になることも確認します（通信断・401・汎用の 503 は停止の証拠にしません）。失敗時は元の設定へ戻し、戻せない場合は手動対応を表示します。
- 秘密の実値・ID トークンは保存しません。

## 6. 費用の注意

- **Cloud SQL**: インスタンスは稼働時間で課金される。停止（`NEVER`）でインスタンス課金は止まるが、**ストレージとバックアップは残る**。夜間の自動処理は 23:00 JST の停止だけで、次の起動は手動の start または deploy に依存する。停止時間は運用次第で、「半分になる」とは限らない（朝の自動起動は #144 を参照）。
- **Cloud Run**: 最小インスタンス 0 なので待機中の課金はない。リクエスト数と実行時間で課金。
- **パブリック IPv4 は付けない**（待機中の IPv4 課金を避ける）。
- **Artifact Registry**: 0.5 GiB まで無料。直近 5 世代を保持し、30 日を超えた古い世代は削除する。
- **予算通知**: 月額（既定 20）と 50% / 90% / 100% で通知。通貨は請求アカウントの通貨に合わせる（USD 以外なら `budget_currency_code` を変える）。
- 概算は `docs/cloud-architecture.md` §8。東京リージョンの実単価・egress は未確認。

## 7. 戻し方

### 7.1 直前のリビジョンへ戻す

```bash
gcloud run revisions list --service remo-trace-front --region asia-northeast1
gcloud run services update-traffic remo-trace-front --region asia-northeast1 \
  --to-revisions REVISION_NAME=100
```

backend も同様。

**Deploy app はチェックアウトしたソースから常にビルドするため、古い `image_tag` を指定しても過去のイメージには戻らない**（同じタグ名で新しい内容を push する）。旧版へ戻す場合は、上のリビジョンの traffic 切り替えを使う。

### 7.2 止める

- 一時停止: **Stop app** の `stop`（DB のデータは残る）。
- 完全に消す: Cloud SQL / Cloud Run の削除は破壊的で、`deletion_protection` が有効。必要な場合だけ軍曹が手動で行う（この文書では手順にしない）。

## 8. よくある失敗

| 症状 | 確認点 |
|---|---|
| deploy が WIF で失敗（`unauthorized_client` など） | `WIF_PROVIDER` が配備用（`terraform output workload_identity_provider`）か。`DEPLOY_SERVICE_ACCOUNT` が `github-deploy` か。リポジトリ・main・`production` の条件に合っているか |
| stop が WIF で失敗 | `STOP_WIF_PROVIDER` / `STOP_SERVICE_ACCOUNT`（`github-stop`）を使っているか。`production` または `production-nightly` か |
| 403（権限不足） | deploy 用 SA の `run.admin`・`artifactregistry.writer`・custom role、実行用 SA の `cloudsql.client` / `secretmanager.secretAccessor` を確認 |
| Secret が見つからない | `terraform output secret_ids` の名前と Cloud Run の参照（`database-url` など）が一致するか。`latest` の版があるか |
| Cloud Run が起動しない（PORT） | Cloud Run が `PORT` を注入する。コンテナは 8080 で待ち受ける（`PORT` を環境変数で設定しない）。front は `HOST=0.0.0.0` |
| DB に接続できない | 停止中（`activationPolicy=NEVER`）でないか。プライベート IP・Direct VPC egress。`sslmode=require` と Cloud SQL の `ENCRYPTED_ONLY`。deploy は停止中なら自動で起動する |
| 画面は出るが API で CORS エラー | backend の `ALLOWED_ORIGINS` が front の URL と一致するか（`localhost` と `127.0.0.1` は別）。deploy が最後に更新する |
| マイグレーションが詰まる | 複数インスタンスでも `schema_migrations` を排他ロックして直列化する。起動ログを確認 |

## 9. 未確認

- 実際の `terraform apply`、deploy / stop / start の実行。
- WIF の `environment` クレームの実値と信頼条件の一致。
- Cloud Run（Direct VPC egress）から TLS 必須の Cloud SQL への実接続。
- 予算通知の到達、東京リージョンの実費用。
- 認証（#123）の追加後の画面ログインと環境変数名（変わる可能性がある）。
