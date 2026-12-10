# infra（Terraform）

v2（クラウド準備）の GCP 資源を再現するための Terraform。担当が行うのはファイル作成と `terraform fmt` / `validate` までで、`plan` / `apply` は軍曹が行う。

設計は `docs/cloud-architecture.md`（#120）、実行時設定は #126 に合わせている。認証（#123）の秘密名が変わったら `variables.tf` の `secret_names` を差し替える。

## 作成される資源

| ファイル | 資源 |
|---|---|
| `artifact_registry.tf` | Artifact Registry の Docker リポジトリ（直近 5 世代を保持し、30 日を超えた古い世代は削除） |
| `network.tf` | Cloud SQL 用の VPC・サブネット・プライベートサービス接続（プライベート IP 用） |
| `sql.tf` | Cloud SQL for PostgreSQL 16（Enterprise・`db-f1-micro`・SSD 10GB・単一ゾーン・自動バックアップ・プライベート IP のみ）とデータベース。起動・停止は Start / Stop app が行い、Deploy app も停止中の DB を起動する。`activation_policy` は既存インスタンスの更新時に `ignore_changes` で変更しない（新規作成は既定の ALWAYS） |
| `secrets.tf` | Secret Manager の秘密の「器」（`database-url` など。値は入れない） |
| `cloud_run.tf` | Cloud Run の front / backend / recognition、実行用サービスアカウント、起動プローブ（`/healthz`）、backend の Direct VPC egress、公開設定 |
| `budget.tf` | 月額予算と通知（金額・通貨・しきい値は変数） |
| `wif.tf` | GitHub Actions 用の Workload Identity Federation、deploy 用 SA と最小権限 |

- front の `BACKEND_PUBLIC_URL` は backend の Cloud Run URL を参照する。
- backend の `DATABASE_URL` は Secret Manager の `database-url`（`latest`）を参照する。値はプライベート IP への TCP 接続（後述）。
- Cloud Run v2 では `PORT` を環境変数で指定しない（Cloud Run が注入する）。コンテナは `container_port = 8080` で待ち受ける。
- backend は SSE を切らないよう、Cloud Run のリクエスト上限を `3600s` にしている。
- recognition は `recognition_enabled`（既定 `false`）が `true` のときだけ作る。秘密の版とイメージが揃い、#196（WebSocket 入力）・#200（GL ライブラリ）が入ってから有効にする。WebSocket で家のカメラ中継から JPEG を受ける。min 0・max 1・Cloud Run の同時リクエスト 6（取り込み 1 + 視聴 4 + 予備 1。取り込みの 1 本制限はアプリ側、`docs/cloud-recognition.md` §10.4）、リクエスト上限 `recognition_timeout_seconds`（既定 3600 秒）、CPU / メモリは `recognition_cpu` / `recognition_memory`（既定 2 / 4Gi）。認証は HMAC トークン（`v1.<kid>.<exp>.<sig>` の4項目、5分期限）を主とし、`GO_API_KEY`（`internal-api-key`）を Secret Manager から読む。HMAC の kid 一覧 `recognition-ingest-keys` をファイルとしてマウントする（`RECOGNITION_INGEST_KEYS_FILE`）。旧 `WS_API_KEY`（`recognition-ingest-secret`）は `recognition_allow_legacy_key=true` の非公開移行中だけ参照する（初回配備では使わない。`docs/DEPLOY.md` §6.7（#231）のローテーション、§6.8（#232）の旧鍵撤去）。`recognition_camera_id` は検出イベントの camera_id（既定 `cloud-camera`）。

- ライブプレビュー（#311）は、recognition の `PREVIEW_ENABLED=true` と、backend の `PREVIEW_WS_URL`（`wss://<認識の URL>/preview`）で有効になる。Terraform は `recognition_enabled=true` かつ `recognition_allow_unauthenticated=true` かつ `preview_ws_url` が空でないときだけ backend に渡す（認識サービスが無効なら URL も残さない）。視聴者がいるときだけ、認識が終わった最新フレームを骨格と組で再配信し、鍵は `internal-api-key` を HMAC に使う（新しい秘密は増やさない）。backend → recognition の URL 参照は循環するため Terraform では `preview_ws_url` 変数（既定 空）で渡し、通常は deploy workflow が認識の配備後に設定する。
- 公開設定は front / backend / recognition で別の変数に分かれ、**サービスごとに独立**している。
  - `front_allow_unauthenticated`: `false`（非公開）が既定。確認は `gcloud run services proxy` で行い、一般公開するときだけ `true` にする（ログインは必須）。
  - `backend_allow_unauthenticated`: **`true`（必須）**。家の recognition・中継役は Cloud Run の IAM トークンを持たず、アプリの鍵だけで backend を呼ぶ。公開したうえで、セッション・`X-API-Key`・`X-Relay-Token` で守る。
  - `recognition_allow_unauthenticated`: 家のカメラ中継から接続するときだけ `true`。`true` でも HMAC トークンを必須にする。旧 `WS_API_KEY` は、非公開かつ `recognition_allow_legacy_key=true` のときだけ使う。

### Terraform と GitHub Actions の公開設定

公開設定は Terraform（IAM）と deploy workflow（Cloud Run の更新）の両方にあり、**同じサービスで同じ値に揃える**。片方だけ変えると、`apply` と deploy のどちらが後かで公開状態が入れ替わる。

| サービス | Terraform 変数 | GitHub Actions の vars | 意味 |
|---|---|---|---|
| front | `front_allow_unauthenticated` | `FRONT_ALLOW_UNAUTHENTICATED` | 非公開が既定。確認は proxy。一般公開するときだけ `true` |
| backend | `backend_allow_unauthenticated` | `BACKEND_ALLOW_UNAUTHENTICATED` | **必須（`true`）**。公開＋アプリ認証（セッション・`X-API-Key`・`X-Relay-Token`）で守る |
| recognition | `recognition_allow_unauthenticated` | `RECOGNITION_ALLOW_UNAUTHENTICATED` | 家のカメラ中継から接続するときだけ `true`。認証は HMAC トークン（`v1.<kid>.<exp>.<sig>`）必須。旧 `WS_API_KEY` は非公開かつ `recognition_allow_legacy_key=true` のときだけ |

- 現在の運用は `front_allow_unauthenticated = false`（front は非公開のまま `gcloud run services proxy` で確認）、`backend_allow_unauthenticated = true`。認識を使う場合は `recognition_allow_unauthenticated = true`。
- backend を公開する理由: 家の recognition・中継役は Cloud Run の IAM トークンを持たず、front の proxy も ID トークンに依存しない。backend を IAM で閉じると `/api/*` と家側の送信が 401 になる。公開しても、アプリの鍵（セッション・`X-API-Key`・`X-Relay-Token`）が無いリクエストは 401 になる。
- 変更するときは Terraform の値を変えて `apply` し、同じ値を GitHub の vars にも設定して deploy する（またはその逆）。サービスごとに独立しているが、IAM と deploy は同じ値に揃える。
- backend を `false` にする場合は、front の実行用 SA に `roles/run.invoker` を付け、家側の recognition・中継役にも ID トークンを持たせる必要がある（現状は未実装）。

## 秘密名と環境変数の対応

Secret Manager の秘密名と、各サービスが読む環境変数の対応。値は書かない。#141 の Cloud Run / deploy workflow と #143 の `secret_names` はこの表に合わせる。秘密の「器」は `secrets.tf` と `variables.tf` の `secret_names` が作り、値は軍曹が入れる。

| Secret Manager の秘密名 | 環境変数名 | 使うサービス | 備考 |
|---|---|---|---|
| `database-url` | `DATABASE_URL` | backend | Cloud SQL への接続文字列（プライベート IP、`sslmode=require`） |
| `internal-api-key` | `INTERNAL_API_KEY`（backend・front） / `GO_API_KEY`（recognition） | backend・front・recognition | 検出イベントの共有鍵。front は中継する実クライアント IP が front 由来であることを示す署名にも同じ値を使う。ライブ表示（#311）の視聴トークンの署名（backend）と検証（recognition）にも使う（取り込み `/ws/frames` は別の鍵 `recognition-ingest-keys`）。recognition は家側で同じ値を `GO_API_KEY` に設定する |
| `relay-token` | `RELAY_TOKEN` | backend・home-relay | 中継 API の共有トークン。home-relay は家側で同じ値を設定する |
| `admin-session-secret` | `SESSION_SECRET` | backend | 画面セッション Cookie の署名鍵 |
| `recognition-ingest-secret` | `WS_API_KEY` | recognition（家のカメラ中継と共有） | 旧方式の静的 `X-API-Key`。`recognition_allow_legacy_key=true` の非公開移行中だけ参照する。初回配備では登録・参照しない（撤去は `docs/DEPLOY.md` §6.8（#232）） |
| `recognition-ingest-keys` | ファイル `/etc/recognition-keys/keys.json` | recognition | HMAC トークンの `{kid: secret}` JSON。ボリュームでマウントし、失効は kid を外す（`docs/DEPLOY.md` §6.7） |
| `admin-password` | `ADMIN_PASSWORD` | backend | 画面ログインのパスワード（#143/#149 で `secret_names` に追加。値の登録は「初回の手順」1. の `-target` apply で器を作成した後） |
| `tuya-access-id` | `TUYA_ACCESS_ID` | backend | 実機の Tuya を使う場合だけ。`TUYA_DRY_RUN=false` のときだけ参照する（#160） |
| `tuya-secret-key` | `TUYA_SECRET_KEY` | backend | 同上 |

- 値はこのリポジトリ・手順書・Terraform に書かない。Secret Manager には軍曹が `gcloud secrets versions add <名前> --data-file=-` で入れる。
- `AUTH_REQUIRED`（backend）は秘密ではなく通常の環境変数で、本番は `true` にする。
- front（Cloud Run）は `BACKEND_PUBLIC_URL`（通常の環境変数）に加え、`internal-api-key` を `INTERNAL_API_KEY` として読む。front が中継時に `X-Client-IP`（実ブラウザ IP）と `X-Proxy-Secret`（この鍵）を付け、backend は鍵が一致するときだけその IP をログイン制限のキーに使う。Cloud Run は backend の `X-Forwarded-For` 右端に front の送信元 IP を足すため、XFF だけでは全ブラウザが同じキーになるのを防ぐ。front はこの鍵をブラウザへ返さない。新しい秘密は増やさない。
- クラウドの recognition は `GO_API_KEY` と、HMAC の kid 一覧をファイルで読む。家のカメラ中継は `CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET` を設定し、5分期限の Bearer トークンを送る。旧 `WS_API_KEY` / `CLOUD_API_KEY` は `recognition_allow_legacy_key=true` の非公開移行中だけ同じ値を使う。home-relay は家側で `RELAY_TOKEN` を設定する。
- backend に渡す秘密は、通常は `database-url`・`admin-password`・`admin-session-secret`・`internal-api-key`・`relay-token` の5件。`TUYA_DRY_RUN=false` の実機モードのときだけ `tuya-access-id`・`tuya-secret-key` を加えた7件になる（#141/#149/#160）。
- dry-run（既定）では Tuya の秘密を参照しないため、値の版を登録していなくても起動できる。実機モードから dry-run に戻すと、deploy が `--remove-secrets` で Tuya の参照を外す。
- `TUYA_REGION` と `TUYA_DRY_RUN` は秘密ではなく通常の env で渡す。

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
3. **Terraform state 用の GCS バケット（初回に必須）**。ローカルの state は Cloud Shell のリセットで失われるため、初回から GCS に置く。state はコミットしない。
   1. state 用のバケットを作る（例: `gsutil mb -l asia-northeast1 -b on gs://YOUR_PROJECT_ID-remo-trace-tfstate`）。
   2. バージョニングを有効にする（例: `gsutil versioning set on gs://YOUR_PROJECT_ID-remo-trace-tfstate`）。
   3. `cp infra/backend.hcl.example infra/backend.hcl` でコピーし、`bucket` を自分のバケット名に書き換える。`infra/backend.hcl` はコミットしない（`.gitignore` 済み）。
   4. バケットは state 専用にし、公開アクセスを禁止する（例: `gsutil iam ch -d allUsers -d allAuthenticatedUsers gs://...`）。書き込めるのは Terraform を実行する軍曹のアカウントだけにし、必要ならバケット単位の IAM で最小権限にする（例: `roles/storage.objectAdmin` を実行者に付ける）。
   5. バケットのバージョニングを有効にし、state を消さない（state を失うと復旧できない。`prevent_destroy` は Terraform 管理外のバケットには効かない）。`deletion_protection` は Cloud SQL / Cloud Run 用で、state バケットには効かない。
4. **DB ユーザーとパスワード**（インスタンス作成後。下の手順 3）。
5. **秘密の値**（器は Terraform が作る。下の手順 4）。
6. **初回のイメージ push**（Cloud Run の作成前に必要。下の手順 5）。
7. **GitHub リポジトリの設定**（deploy workflow 側）
   - 変数: `GCP_PROJECT_ID`、`GCP_REGION`、`ARTIFACT_REPOSITORY`（`terraform output artifact_repository`）
   - 変数: `WIF_PROVIDER`（`terraform output workload_identity_provider`）、`DEPLOY_SERVICE_ACCOUNT`（`terraform output deploy_service_account_email`）
   - 変数: `RUNTIME_SERVICE_ACCOUNT`、`CLOUD_SQL_INSTANCE`、`BACKEND_SERVICE_NAME`、`FRONT_SERVICE_NAME`、`TUYA_DRY_RUN`、`TUYA_REGION`
   - 公開設定: `FRONT_ALLOW_UNAUTHENTICATED=false` / `BACKEND_ALLOW_UNAUTHENTICATED=true`（Terraform の `front_allow_unauthenticated = false` / `backend_allow_unauthenticated = true` と同じ値にする。対応は上の「Terraform と GitHub Actions の公開設定」を参照）
   - 秘密は使わない（WIF）。

## 初回の手順（軍曹）

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars   # project_id / billing_account / 通貨を書く
cp backend.hcl.example backend.hcl             # bucket を自分の state バケット名に書き換える
terraform init -backend-config=backend.hcl
terraform fmt -check
terraform validate
```

### 1. 先行する資源だけを作る

Cloud Run はイメージと Secret の値が無いと起動できないため、先に DB・レジストリ・Secret の器を作る（ネットワークは DB の依存として作られる）。

```bash
terraform apply \
  -target=google_artifact_registry_repository.images \
  -target=google_sql_database_instance.main \
  -target=google_sql_database.app \
  -target=google_secret_manager_secret.this
```

### 2. DB ユーザーと秘密の値

プライベート IP を確認する。

```bash
terraform output -raw cloud_sql_private_ip
```

DB ユーザーを作る（パスワードはチャット・リポジトリに書かない）。

```bash
gcloud sql users create remo_trace --instance=remo-trace-db --password='...'
```

秘密の値を入れる。`database-url` は**プライベート IP の TCP 接続**にし、TLS を必須にする（Cloud SQL 側も `ssl_mode = "ENCRYPTED_ONLY"`。パスワードは URL エンコードする）。

```text
postgres://USER:PASSWORD@PRIVATE_IP:5432/remo_trace?sslmode=require
```

```bash
gcloud secrets versions add database-url --data-file=-
gcloud secrets versions add internal-api-key --data-file=-
# relay-token / admin-session-secret / tuya-access-id / tuya-secret-key も同様（#123 の実装に合わせる）
```

### 3. 初回イメージの push

Cloud Run の作成前に、Artifact Registry へ front / backend のイメージを置く。

```bash
REPO="$(terraform output -raw artifact_repository)"
gcloud auth configure-docker "${REPO%%/*}"
docker build -t "${REPO}/backend:latest" ../backend && docker push "${REPO}/backend:latest"
docker build -t "${REPO}/front:latest" ../front && docker push "${REPO}/front:latest"
```

### 4. 全体を apply

Secret の値・イメージ・実行用 SA の権限がそろってから作る。

```bash
terraform plan    # 差分を確認（担当は実行しない）
terraform apply   # 軍曹が実行
```

**再 apply の注意**: `image_tag` は front / backend / recognition の3サービス共通。初回は §3.4 のタグでよいが、再 apply では現在配備中のタグを入れ、揃っていない場合は `front_image` / `backend_image` / `recognition_image` で個別に明示する。未設定のまま既定 `latest` で apply すると、Cloud Run のイメージが `:latest` に戻る。`allowed_origins` も初回を除き空のまま apply しない（backend の CORS が空になる）。再 apply では必須サービス（front / backend、認識が有効なら recognition）の未検出・取得失敗・イメージ空を止め、front URL の取得失敗・空、traffic 一覧の取得失敗・解析失敗・空一覧も止める。分割配信・切り戻し時は、traffic が向いている**すべての**リビジョンの image を確認し（任意の1つを代表にしない）、同一サービス内で複数イメージが配信されている場合は維持方針を決めるまで止める。plan が失敗したら apply しない。現在値は `gcloud run services describe <service> --format='value(spec.template.spec.containers[0].image)'`、URL は `--format='value(status.url)'`、traffic は `--format='value(status.traffic)'` で確認する。

### 5. front の URL を CORS に反映

`terraform output front_url` を確認し、`allowed_origins` に入れて再 apply する（deploy workflow でも更新される）。

```bash
# terraform.tfvars
# allowed_origins = "https://remo-trace-front-xxxxx.a.run.app"
terraform apply
```

以降の更新は deploy workflow（#128）で行う。

## 予算

- `budget_amount_usd` と `budget_currency_code` を変数で指定する。**通貨は請求アカウントの通貨に合わせる**（USD 以外なら API に拒否される）。
- `budget_threshold_percents`（既定 50% / 90% / 100%）で通知する。
- 通知は請求管理者に届く（Pub/Sub は使わない）。メール配信を追加したい場合は別 issue。

## 権限

- deploy 用 SA（`github-deploy`）: `run.admin`、`artifactregistry.writer`、実行用 SA に限定した `iam.serviceAccountUser`、Cloud SQL の起動確認用の最小権限（custom role）。
- 夜間・手動停止用 SA（`github-stop`）: custom role で Cloud SQL の get/update、Cloud Run services の get/update、`run.operations.get`、`run.revisions.list` を持つ。`run.revisions.list` は `gcloud run services update --min-instances` が既存リビジョンを参照するために必要。さらに **images リポジトリ限定**の `roles/artifactregistry.reader` を持つ（Cloud Run の min-instances 更新がイメージを参照するため。`_iam_member` の非 authoritative な付与）。**実行用 SA に限定した `roles/iam.serviceAccountUser`** も持つ（Cloud Run の更新で実行用 SA の `iam.serviceaccounts.actAs` が必要。プロジェクト全体には付けない）。配備権限は持たない。
  - 応急処置（Terraform の apply を待てないとき）: 対象を実行用 SA に限定して手動で付ける。`add-iam-policy-binding` は既存の bindings を残すため、Terraform の `_iam_member` と同じ付与と衝突しない。`PROJECT_ID` は自分のプロジェクトにする。

    ```bash
    gcloud iam service-accounts add-iam-policy-binding \
      "remo-trace-runtime@PROJECT_ID.iam.gserviceaccount.com" \
      --member="serviceAccount:github-stop@PROJECT_ID.iam.gserviceaccount.com" \
      --role="roles/iam.serviceAccountUser"
    ```
- WIF は deploy 用と stop 用で**プールごと分け**、provider の信頼条件は `workflow_ref`（main の deploy-app.yml / deploy-stop.yml）と ref・environment（deploy は production、stop は production または production-nightly）まで限定する。同じプールだと principalSet が同じになり、停止用 SA を配備から impersonate できてしまうため。
- 実行用 SA: `cloudsql.client`、`secretmanager.secretAccessor`、`logging.logWriter`。
- backend は**公開（`backend_allow_unauthenticated = true`）を前提**にする。家の recognition・中継役は Cloud Run の IAM トークンを持たず、アプリの鍵（`X-API-Key` / `X-Relay-Token`）で守る。非公開にする場合は、front の実行用 SA に `roles/run.invoker` を付け、家側の 2 つにも ID トークンを持たせる必要がある（現状は未実装）。

## 注意・未確認

- このリポジトリでは `validate` までしか実行していない。実際の `plan` / `apply`、Cloud Run（Direct VPC egress）からプライベート IP の Cloud SQL への実接続、Secret Manager の参照、予算通知の到達は未確認。
- Direct VPC egress の `PRIVATE_RANGES_ONLY` で 10.x の Cloud SQL へ届く想定。実接続は未確認。
- `deletion_protection` は既定 `true`。停止は Cloud SQL の停止で行い、削除はしない想定。
