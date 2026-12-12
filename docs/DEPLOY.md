# クラウド（GCP）の準備と deploy / stop

軍曹が Google Cloud に準備をしたあと、GitHub Actions から deploy / stop するまでの手順書。

- 設計・費用の根拠は `docs/cloud-architecture.md`（#120）を参照する。
- 資源の定義は `infra/`（#121）、ワークフローは `.github/workflows/deploy-app.yml` と `deploy-stop.yml`（#128）。
- 秘密の値（パスワード・鍵・URL の一部）は、この文書・リポジトリ・チャットに書かない。

> この文書の手順は実際のクラウドで未確認の部分がある（末尾の「未確認」を参照）。

## 1. 構成

| 場所 | 資源 |
|---|---|
| Cloud Run | `remo-trace-front`（React Router の SSR）、`remo-trace-backend`（Go API）、`remo-trace-recognition`（認識。任意・`recognition_enabled`） |
| Cloud SQL | PostgreSQL 16（インスタンス `remo-trace-db`、DB `remo_trace`） |
| Artifact Registry | Docker リポジトリ `remo-trace`（イメージは `front` / `backend` / `recognition`） |
| Secret Manager | `database-url`、`internal-api-key`、`relay-token`、`admin-session-secret`、`admin-password`、`recognition-ingest-keys`（HMAC の kid 一覧）、`recognition-ingest-secret`（旧鍵。非公開移行/ロールバック用）、`tuya-access-id`、`tuya-secret-key` |
| Workload Identity Federation | 配備用 `github` プール / `github-oidc`、停止用 `github-stop` プール / `github-oidc-stop` |
| サービスアカウント | 配備 `github-deploy`、停止 `github-stop`、実行 `remo-trace-runtime` |

カメラ・赤外線は家に残る（クラウドから家へ接続しない）。認識は家（従来）でも、クラウドの `remo-trace-recognition`（§6、任意）でも動かせる。クラウドの場合は家のカメラ中継が JPEG を WebSocket で送り、認識は検出だけを backend へ送る。画面と API は Cloud Run、DB は Cloud SQL、イメージは Artifact Registry、秘密は Secret Manager に置く。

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
   | `TUYA_REGION` | Tuya のデータセンター（`jp` / `us` / `eu` / `cn` / `in`。実機の登録先に合わせる） |
   | `TUYA_DRY_RUN` | `true`（実機を使うときだけ `false`） |
   | `PLUG_A_ID` / `PLUG_B_ID` / `PLUG_C_ID` | 実機の Tuya プラグの device ID（§3.3 の「実機の Tuya プラグを使う」）。使わないプラグは空。実値はこの文書・リポジトリに書かない |
   | `FRONT_ALLOW_UNAUTHENTICATED` | `false`（front は非公開のまま。確認は §3.8 の `gcloud run services proxy` で行う。一般公開する場合だけ `true` にするが、ログインは必須） |
   | `BACKEND_ALLOW_UNAUTHENTICATED` | `true`（**必須**。家の recognition・中継役は Cloud Run の IAM トークンを持たないため、backend を公開し、セッション・`X-API-Key`・`X-Relay-Token` で守る） |
   | `RECOGNITION_ENABLED` | `false`（認識をクラウドで動かすときだけ `true`。§6） |
   | `RECOGNITION_SERVICE_NAME` | `remo-trace-recognition` |
   | `RECOGNITION_CAMERA_ID` | 検出イベントの camera_id（既定 `cloud-camera`）。既定値は migration 010 で cameras に登録済み。別の ID にする場合は cameras への登録が必要（§6.3） |
   | `RECOGNITION_ALLOW_UNAUTHENTICATED` | `true`（家のカメラ中継から接続する場合。認証は HMAC トークン、移行中だけ `WS_API_KEY` も可） |
   | `RECOGNITION_CPU` / `RECOGNITION_MEMORY` | Terraform の `recognition_cpu` / `recognition_memory` と同じ値（既定 `2` / `4Gi`） |
   | `RECOGNITION_TIMEOUT_SECONDS` | Terraform の `recognition_timeout_seconds` と同じ値（1〜3600、既定 `3600`） |
   | `BACKEND_MIN_INSTANCES` / `BACKEND_MAX_INSTANCES` | backend の台数（既定 `0` / `3`）。展示中は `1` / `1`、展示後は `0` / `3` に戻す（§6.10） |
   | `IR_RELAY_MODE` | `true`（クラウドは home-relay 経由。ローカルで直接送る場合だけ `false`。§6.11） |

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

DB ユーザーを作る。パスワードは `database-url` にそのまま入るため、**記号を含まない hex** で生成する（記号を使う場合は URL エンコードする）。パスワードはチャット・リポジトリに書かない。同じシェルで続けて Secret に登録する。

```bash
DB_PASSWORD="$(openssl rand -hex 24)"
gcloud sql users create remo_trace --instance=remo-trace-db --password="${DB_PASSWORD}"
```

既に DB ユーザーがある環境でパスワードを作り直す場合は、`gcloud sql users set-password remo_trace --instance=remo-trace-db --password="${DB_PASSWORD}"` も実行する。

Secret Manager に値を入れる前に、#149（issue-141）の変更と「1. 先行する資源だけを作る」の `-target` apply で秘密の「器」（`admin-password` を含む）が作成済みであること。`database-url` はプライベート IP への TCP 接続で、TLS を必須にする（Cloud SQL 側も `ENCRYPTED_ONLY`）。

```text
postgres://USER:PASSWORD@PRIVATE_IP:5432/remo_trace?sslmode=require
```

Secret Manager には**末尾の改行を含めずに**登録する。改行が混ざると `INTERNAL_API_KEY` などの値が一致せず 401 になる（初回配備で発生）。`echo` や here-string（`<<<`）は改行を足すため使わず、`printf '%s'` で渡す。

```bash
# DB 接続文字列（上で生成した DB_PASSWORD を同じシェルで使う。記号を含む場合は URL エンコードする）
printf '%s' "postgres://remo_trace:${DB_PASSWORD}@PRIVATE_IP:5432/remo_trace?sslmode=require" \
  | gcloud secrets versions add database-url --data-file=-

# 32 バイトの hex（64 文字）を生成して登録する。家側に設定するときだけ値を使う
INTERNAL_API_KEY="$(openssl rand -hex 32)"
printf '%s' "${INTERNAL_API_KEY}" | gcloud secrets versions add internal-api-key --data-file=-

RELAY_TOKEN="$(openssl rand -hex 32)"
printf '%s' "${RELAY_TOKEN}" | gcloud secrets versions add relay-token --data-file=-

# HMAC の kid 一覧（security §2.1）。kid は小文字英数字 1〜16 文字（例 k1）。
# 秘密は画面に出さず、権限 600 の recognition-token-secret-<kid>.txt に書く。
# 前提: infra の terraform apply で recognition-ingest-keys が作成済み。
bash scripts/cloud/register-recognition-keys.sh --kid k1
# 表示されたファイル recognition-token-secret-k1.txt の中身（改行なし）を、
# 家の CLOUD_TOKEN_SECRET に設定する。削除は家へ渡したあとに行う（下記）。

SESSION_SECRET="$(openssl rand -hex 32)"
printf '%s' "${SESSION_SECRET}" | gcloud secrets versions add admin-session-secret --data-file=-

# 画面ログインのパスワード（16 文字以上を推奨。アプリは長さを強制しない）。末尾改行を入れない
read -rsp "admin password: " ADMIN_PASSWORD; echo
printf '%s' "${ADMIN_PASSWORD}" | gcloud secrets versions add admin-password --data-file=-

# 実機の Tuya を使う場合だけ（TUYA_DRY_RUN=false）。dry-run では登録不要
read -rsp "Tuya access id: " TUYA_ACCESS_ID; echo
printf '%s' "${TUYA_ACCESS_ID}" | gcloud secrets versions add tuya-access-id --data-file=-
read -rsp "Tuya secret key: " TUYA_SECRET_KEY; echo
printf '%s' "${TUYA_SECRET_KEY}" | gcloud secrets versions add tuya-secret-key --data-file=-
```

HMAC 鍵の追加・確認の詳細は [scripts/cloud/README.md](../scripts/cloud/README.md)。別プロジェクトでは、登録と確認の両方に `--project <ID>` を付ける。`recognition-token-secret-k1.txt` は、中身を家の `CLOUD_TOKEN_SECRET` に設定したあとで `rm -f recognition-token-secret-k1.txt` により削除する（先に消さない）。

確認:

```bash
gcloud secrets versions list database-url   # 有効な版があること
gcloud secrets versions access latest --secret=internal-api-key | wc -c
# 64 なら改行なし。65 なら末尾に改行が入っている（登録し直す）
```

- `internal-api-key` は recognition の `GO_API_KEY`、`relay-token` は home-relay の `RELAY_TOKEN` に**同じ値**を設定する。家側へも `printf '%s'` で改行を付けずに渡す。
- `recognition-ingest-keys` は、HMAC トークンの有効な kid の一覧（`{kid: secret}` の JSON、改行なし）。認識サービスには**ファイル** `/etc/recognition-keys/keys.json` としてマウントし、`RECOGNITION_INGEST_KEYS_FILE` で場所を渡す。失効は一覧から kid を外す（§6.7）。
- `$(openssl rand -hex 32)` はコマンド置換が末尾の改行を除くため、そのまま `printf '%s'` に渡せる。`openssl rand -hex 32 | ...` と直接つなぐ場合は `tr -d '\n'` を挟む。
- 値はこの文書・リポジトリ・チャットに書かない。`ADMIN_PASSWORD` は `read -rsp` で入力し、コマンドライン履歴に残さない。

#### 旧 X-API-Key（既存の非公開環境の移行用。初回配備では不要）

初回配備は HMAC 専用のため、`recognition-ingest-secret` は登録しない。既存の非公開環境を旧 `X-API-Key` から移行する場合だけ、次を実行する。

```bash
RECOGNITION_INGEST_KEY="$(openssl rand -hex 32)"
printf '%s' "${RECOGNITION_INGEST_KEY}" | gcloud secrets versions add recognition-ingest-secret --data-file=-
```

#### 既存の値を入れ直す（新しい版の追加）

Secret Manager は版単位で、`versions add` は常に新しい版を追加する（既存の版は消えない）。改行付きの値だった、または値を変える場合は、上の `printf '%s'` で新しい版を追加する。

```bash
INTERNAL_API_KEY="$(openssl rand -hex 32)"
printf '%s' "${INTERNAL_API_KEY}" | gcloud secrets versions add internal-api-key --data-file=-
gcloud secrets versions list internal-api-key   # 新しい版が ENABLED で先頭に増える
```

- Cloud Run は `:latest` を**インスタンス起動時**に解決する。稼働中のインスタンスは再起動するまで古い値のまま。`min_instance_count=0` のため、`versions add` の後に deploy しなくても、次のリクエストで新しいインスタンスが起動すると新しい値になる（既存インスタンスが残っている間は混在し得る）。
- **改行だけを直す場合は同じ値**の新しい版を追加するので、家側の設定は変えなくてよい。
- 値を変える場合は、新しい版を追加した後に家側の `GO_API_KEY` / `RELAY_TOKEN` も同じ値へ更新する。切り替え中は一時的に 401 になり得るため、短時間で両方を更新する（認識・中継を止められる時間に行う）。
- 古い版は、新しい値で `/internal/detections` やログインを確認してから無効化する（`gcloud secrets versions disable <版番号> --secret=<秘密名>`）。

#### Secret 名 → 環境変数 → サービスの対応

対応表は `infra/README.md` の「秘密名と環境変数の対応」を正とする（ここには重複して置かない）。`deploy-app.yml` の `--update-secrets`（dry-run では `--remove-secrets`）と Terraform の `secret_names` も同じ表に合わせる。

- backend に渡す秘密は、通常は `database-url`・`admin-password`・`admin-session-secret`・`internal-api-key`・`relay-token` の5件。`TUYA_DRY_RUN=false` の実機モードのときだけ `tuya-access-id`・`tuya-secret-key` を加えた7件になる（#141/#149/#160）。
- dry-run（既定）では Tuya の秘密を参照しないため、値の版を登録していなくても起動できる。実機モードから dry-run に戻すと、deploy が `--remove-secrets` で Tuya の参照を外す。
- `TUYA_REGION` と `TUYA_DRY_RUN` は通常の env で渡す。`TUYA_DRY_RUN` は backend と同じ真偽値（true/false/1/0/t/f など）を受け付け、それ以外は deploy が早期に失敗する。
- recognition は家側で `GO_API_KEY`、home-relay は `RELAY_TOKEN` に同じ値を設定する（Secret Manager を直接は読まない）。

#### 実機の Tuya プラグを使う（#292）

dry-run（既定）では実機は動かない。実機のプラグA/B/Cを操作するには、Tuya の Access ID・Secret Key に加えて、各プラグの device ID を backend に渡す。

1. Tuya IoT Platform のプロジェクトに対象のプラグをリンクし、Access ID・Secret Key・各プラグの device ID を確認する。`TUYA_REGION` はプロジェクトのデータセンター（`jp`/`us`/`eu`/`cn`/`in`）に合わせる。
2. Access ID と Secret Key を Secret Manager に入れる（§3.3 の `tuya-access-id` / `tuya-secret-key`）。値はコマンドライン履歴・文書・チャットに残さない。
3. device ID（秘密ではない）を次のどちらかで渡す。**両方を使う場合は同じ値にし、片方を正とする**（deploy と `terraform apply` の後勝ちになる）。
   - GitHub の vars（deploy で渡す）: `TUYA_DRY_RUN=false`、`TUYA_REGION`、`PLUG_A_ID`、`PLUG_B_ID`、`PLUG_C_ID`。空の項目は backend の env に含めない。device ID は英数字・`_`・`-` だけ（backend と同じ形式）。登録後に Deploy app を実行する。
   - Terraform（`terraform apply` で渡す）: `infra/terraform.tfvars` に `tuya_dry_run = false`、`tuya_region`、`plug_a_id`、`plug_b_id`、`plug_c_id` を入れて apply する（例は `terraform.tfvars.example`）。空の項目は env を作らない。実値はコミットしない。
     **この経路でも、通常の Deploy app を続けるなら GitHub vars の `TUYA_DRY_RUN=false` と `TUYA_REGION` を同じ値にする**。Deploy app は未設定時に既定（`true` / `us`）を適用するため、設定しないと次の deploy で dry-run に戻り、Tuya の秘密参照も外れる。device ID は deploy では空のままにしておけば Terraform の値を消さない。
4. deploy 後に backend の env を確認する（device ID は秘密ではないが、値は画面に出さず名前だけ確認する）。

   ```bash
   gcloud run services describe remo-trace-backend --region asia-northeast1 --format=json \
     | jq -r '.. | objects | select((.name? // "") == "TUYA_DRY_RUN" or ((.name? // "") | startswith("PLUG_")))
              | if .name == "TUYA_DRY_RUN" then "\(.name)=\(.value)" else .name end'
   ```

   `PLUG_A_ID` / `PLUG_B_ID` / `PLUG_C_ID` のうち設定したものだけが出て、`TUYA_DRY_RUN=false` も確認できる。
5. 画面にログインし、プラグA/B/Cのオン・オフを実行する。実機が切り替わり、操作ログが `SUCCESS` になれば配線できている。`FAILED` のときは操作ログの詳細を見る。
   - `Tuya device ID is not configured`: そのプラグの `PLUG_*_ID` が backend に渡っていない。
   - `Tuya device ID contains invalid characters`: device ID の打ち間違い。
   - Tuya 側の認証エラー: `tuya-access-id` / `tuya-secret-key` の値と `TUYA_REGION` がプロジェクトと一致するか確認する。
6. 認識から動かす場合も、同じ操作ログで `SUCCESS` / `FAILED` を確認できる。dry-run の間は実機を操作せず成功として記録されるため、実機の確認にはならない。
7. device ID を外すときは、外す変数だけを指定する。GitHub vars を空にするだけでは現在のリビジョンの env は残るため、次のどちらかで解除する。
   - deploy で設定した値: 対象の変数だけを `--remove-env-vars` で外す（残すプラグは指定しない。例は B のみ）。

     ```bash
     gcloud run services update remo-trace-backend --region asia-northeast1 --remove-env-vars PLUG_B_ID
     ```

     そのあと GitHub vars の `PLUG_B_ID` も空にする（残っていると次の deploy で戻る）。
   - Terraform で設定した値: `terraform.tfvars` の対象だけを空（例: `plug_b_id = ""`）にして apply する。Terraform がその env だけを外す。GitHub vars 側も空にしておく。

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

Secret の値・イメージ・実行用 SA の権限がそろってから作る。**apply の前に、現在の配備を巻き戻さないことを確認する。**

- [ ] `image_tag` は front / backend / recognition の**3サービス共通**の既定タグ。再 apply では、現在配備中の各サービスのタグを確認し、共通で揃っているならそのタグを入れる。揃っていない場合は `front_image` / `backend_image` / `recognition_image` で**サービスごとに明示**する（認識が無効なら recognition は不要）。初回は §3.4 で push したタグ（例 `latest`）。未設定のまま既定 `latest` で apply すると、`:latest` に戻る。
- [ ] `allowed_origins` に現在の front URL を入れる。初回は front がまだ無いので空でよい（§3.7 で入れて再 apply する）。**2回目以降**は空のまま apply すると、backend の CORS 許可が空になる。
- [ ] traffic を分割している、またはリビジョンを切り戻している場合は、サービス定義の image ではなく、**traffic が向いているすべてのリビジョン**の image を確認する（任意の1つを代表にしない）。
- [ ] 再 apply 時の確認コマンドが失敗したら、apply に進まない（必須サービスの未検出、traffic 一覧の取得・解析失敗、空一覧、イメージ・URL の空も止める）。同一サービス内で複数イメージが配信されている場合は、維持方針を決めるまで止める。plan が失敗したら apply しない。

**初回（Cloud Run をまだ作っていない）**: 配備中のイメージは無い。§3.4 で push したタグを `image_tag` に入れる（例 `latest`）。`allowed_origins` は空でよい（§3.7 で入れる）。

```bash
terraform plan     # image_tag が意図したタグか
```

plan が成功し、差分を確認してから apply する。plan が失敗したら apply しない。

```bash
terraform apply
```

**再 apply（Deploy app で配備済み）**: 次の確認がすべて成功してから apply する。`services` は必須サービス。認識が有効なら `remo-trace-recognition` を追加する。

```bash
(
  set -euo pipefail
  region="asia-northeast1"
  services=(remo-trace-front remo-trace-backend)
  # 認識が有効なら次を有効にする
  # services+=(remo-trace-recognition)

  # 必須サービスの現在イメージ（未検出・取得失敗・空は止める）
  for service in "${services[@]}"; do
    if ! output="$(gcloud run services describe "${service}" --region "${region}" \
      --format='value(spec.template.spec.containers[0].image)' 2>&1)"; then
      printf '取得に失敗（必須）: %s: %s\n' "${service}" "${output}" >&2
      exit 1
    fi
    if [ -z "${output}" ]; then
      printf 'イメージが空です: %s\n' "${service}" >&2
      exit 1
    fi
    printf '%s: %s\n' "${service}" "${output}"
  done

  # front の URL（CORS）。取得失敗・空は止める
  if ! front_url="$(gcloud run services describe remo-trace-front --region "${region}" \
    --format='value(status.url)')"; then
    printf 'front URL の取得に失敗\n' >&2
    exit 1
  fi
  if [ -z "${front_url}" ]; then
    printf 'front URL が空です\n' >&2
    exit 1
  fi
  printf 'front URL: %s\n' "${front_url}"

  # traffic が向いている全リビジョンの image（分割・切り戻し）
  for service in "${services[@]}"; do
    if ! traffic_json="$(gcloud run services describe "${service}" --region "${region}" \
      --format=json 2>&1)"; then
      printf '配信先一覧の取得に失敗: %s: %s\n' "${service}" "${traffic_json}" >&2
      exit 1
    fi
    if ! revisions="$(printf '%s' "${traffic_json}" | python3 -c '
import json, sys
data = json.load(sys.stdin)
for item in (data.get("status", {}).get("traffic") or []):
    name = item.get("revisionName")
    if name:
        print(name)
' 2>/dev/null)"; then
      printf '配信先一覧を解析できません: %s\n' "${service}" >&2
      exit 1
    fi
    if [ -z "${revisions}" ]; then
      printf '配信先リビジョンが空です: %s\n' "${service}" >&2
      exit 1
    fi
    serving_image=""
    while IFS= read -r revision; do
      [ -n "${revision}" ] || continue
      if ! image="$(gcloud run revisions describe "${revision}" --region "${region}" \
        --format='value(spec.containers[0].image)')"; then
        printf 'リビジョンの image 取得に失敗: %s / %s\n' "${service}" "${revision}" >&2
        exit 1
      fi
      if [ -z "${image}" ]; then
        printf 'リビジョンの image が空です: %s / %s\n' "${service}" "${revision}" >&2
        exit 1
      fi
      printf '%s / %s: %s\n' "${service}" "${revision}" "${image}"
      if [ -z "${serving_image}" ]; then
        serving_image="${image}"
      elif [ "${image}" != "${serving_image}" ]; then
        printf '同じサービス内で複数イメージが配信中です: %s。維持方針を決めるまで apply しない\n' "${service}" >&2
        exit 1
      fi
    done <<< "${revisions}"
  done
)
```

traffic 一覧が空・取得失敗・解析失敗、イメージや URL が空、同じサービス内で複数イメージが配信されている場合は、apply に進まない。表示されたタグが揃っていれば `image_tag` にその値、揃わなければ `front_image` / `backend_image` / `recognition_image` で個別に指定する（同一サービス内の複数イメージは、どれを残すか決めてから apply する）。

```bash
terraform plan     # 差分を見る（イメージが :latest や CORS 空に戻っていないか）
```

plan が成功し、差分を確認してから apply する。plan が失敗したら apply しない。

```bash
terraform apply
```

#### 停止用 SA の actAs 権限だけを追加する（#294）

既に配備済みの環境で、stop の Cloud Run 更新だけが `iam.serviceaccounts.actAs` で失敗する場合、`google_service_account_iam_member.stopper_service_account_user` だけを追加する。**apply の前に plan で、追加がこの1件だけであることを確認する。**

```bash
cd infra
terraform plan -target=google_service_account_iam_member.stopper_service_account_user
```

- `Plan: 1 to add, 0 to change, 0 to destroy.` で、追加が `google_service_account_iam_member.stopper_service_account_user` だけなら OK。
- それ以外の差分が出た、または plan が失敗した場合は apply しない。§3.5 の確認（イメージ・CORS）を済ませる。

```bash
terraform apply -target=google_service_account_iam_member.stopper_service_account_user
```

- これは stop 用 SA から実行用 SA への `roles/iam.serviceAccountUser` を、実行用 SA に限定して追加する（プロジェクト全体には付けない）。
- 軍曹が既に手動で同じ権限を付けている場合も、`_iam_member` は非 authoritative なので plan は 1 add のままで、apply が他の bindings を消すことはない。
- Terraform を待てないときの応急処置は `infra/README.md` の「権限」にある `gcloud iam service-accounts add-iam-policy-binding` を使う。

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

`terraform.tfvars` の `allowed_origins` に front の URL を入れ、`image_tag` も現在配備中のタグのままか確認して再 apply する（§3.5 のチェック。認識が有効なら recognition も含める。個別イメージを指定している場合は `front_image` / `backend_image` / `recognition_image` を維持する）。分割配信・切り戻し時は、§3.5 の手順で traffic が向いている全リビジョンを確認する。`allowed_origins` が空、または `image_tag` が違うまま apply すると、CORS と配備済みイメージが巻き戻る。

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

現在の運用は **backend を公開**（`BACKEND_ALLOW_UNAUTHENTICATED=true`）し、アプリの鍵（セッション・`X-API-Key`・`X-Relay-Token`）で守る。家の recognition・中継役は Cloud Run の IAM トークンを持たず、front の proxy も ID トークンに依存しない構成（初回配備では backend 非公開のため `/api/*` が 401）なので、backend を IAM で閉じると届かない。

**front は非公開**（`FRONT_ALLOW_UNAUTHENTICATED=false`）のままにする。front の確認は下の `gcloud run services proxy` を使う。非公開の Cloud Run は認証なしの `curl` では 403 になるため、呼び出し権限のあるアカウントでプロキシか ID トークンを使う。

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
curl --max-time 10 -fsS http://127.0.0.1:18081/api/healthz
curl --max-time 10 -fsS http://127.0.0.1:18080/api/healthz
```

2つとも成功（`{"status":"ok"}`）するまで確認する。終わったら端末1のプロキシを Ctrl+C で止める。

または ID トークンを付ける（audience が必要な場合は `gcloud auth print-identity-token --audiences=<URL>`）。

```bash
TOKEN="$(gcloud auth print-identity-token)"
curl -fsS -H "Authorization: Bearer ${TOKEN}" "<URL>/api/healthz"
```

画面の確認は、front を一般公開しない場合は `gcloud run services proxy remo-trace-front --region asia-northeast1 --port 18080` を起動したまま、ブラウザで `http://127.0.0.1:18080` を開き、管理画面のパスワードでログインする（未ログインでは管理 API が 401）。backend は公開だが、`/api/*` はセッション、`/internal/detections` は `X-API-Key`、`/api/relay/*` は `X-Relay-Token` が無いと 401 になる。

## 4. 日常の deploy

1. GitHub の Actions → **Deploy app** → Run workflow。
2. `image_tag` は空でよい（この実行のコミット SHA がタグになる）。タグは「今回ビルドしたイメージの名前」で、過去のイメージを指すものではない（旧版へ戻すのは §8.1 のリビジョン切り替え）。
3. `production` の承認を押す。
4. 完了後、Actions の Summary に front / backend の URL が出る。backend は公開なので、`<backend の URL>/api/healthz` を直接 `curl` できる。front は非公開のままなので、`gcloud run services proxy` で `http://127.0.0.1:18080/api/healthz` と画面のログインを確認する（§3.8）。front を一般公開した構成だけ、front の URL を直接開いて確認する。

deploy は次を行う。

- backend / front（と、認識が有効なら recognition）のイメージをビルドして Artifact Registry へ push。
- Cloud SQL が停止中（`settings.activationPolicy=NEVER`）なら起動し、`RUNNABLE` になるまで待つ。
- backend を更新（DB URL は Secret、CORS は front の URL）。front を更新（API の URL は実行時の環境変数）。
- 最後に backend の `ALLOWED_ORIGINS` を front の URL に合わせる。
- 認識は `RECOGNITION_ENABLED=true` のときだけ、**front の後**に配備する（認識の失敗で front の配備が止まらないようにする）。min 0 で、家のカメラ中継が接続したときだけ起動する。

## 5. 停止と再開

### 5.1 手動 stop

Actions → **Start / Stop app** → Run workflow → `action: stop` → `production` の承認。

- Cloud Run を**先に**最小 0 にしてから、Cloud SQL を停止する（`activationPolicy=NEVER`）。逆順だと、新しいリビジョンの startup probe（`/healthz` は DB 必須）が DB 停止で失敗する。
- Cloud Run は **minScale が 0 より大きいサービスだけ**更新し、既に 0 のサービスは触らない（不要なリビジョンを作らない）。
- **backend の更新が必要なときだけ** DB を必要とする。backend が更新対象で Cloud SQL が `NEVER` の場合だけ、一時的に `ALWAYS` で起動し、`ALWAYS` かつ `RUNNABLE` を待ってから更新し、最後に停止する。起動は手動 start と同じく `--async` の操作 ID を追跡する（同期の待機上限で打ち切られないように）。所要時間を見て job の上限は 30 分。
- backend が更新対象でない場合、front / 認識の更新に DB は不要なので起動しない。
- DB の準備（状態の取得・起動・起動操作の解析・`RUNNABLE` 待ち）に失敗しても、front / 認識の停止は続け、backend だけ更新をスキップして job を失敗させる。
- 1 サービスでも更新に失敗した場合、job を失敗させる。DB をこの job が一時起動した場合は**元の停止状態（`NEVER`）に戻し**（起動直後の状態取得に失敗した場合も含む）、元から起動していた場合はそのままにする。復元が 409 などで競合した場合は 10 分まで再試行し、`activationPolicy=NEVER` を確認する。
- 対象は backend / front / 認識（無いサービスは skip）。
- 認識は WebSocket が開いている間はインスタンスが残る。**止めるときは家のカメラ中継も止める**（§6.5）。

Cloud SQL の起動・停止は **Start / Stop app** が行う。**Deploy app も、停止中の DB を起動して待つ**（§5.3）。Terraform は**既存インスタンスの更新時**に `activation_policy` を変更しない（`infra/sql.tf` の `ignore_changes`）。新規作成時は Cloud SQL の既定（`ALWAYS`）に従う。

停止用 SA には、Cloud Run の min-instances 更新がイメージを参照するため、**images リポジトリ限定**の `roles/artifactregistry.reader` が付く。Terraform の `_iam_member` は非 authoritative で、手動で付けた同じ role と衝突しない。また、Cloud Run の更新で実行用 SA の新しいリビジョンを作るため、**実行用 SA に限定した `roles/iam.serviceAccountUser`** も必要（#294。プロジェクト全体には付けない）。付与は §3.5 の「停止用 SA の actAs 権限だけを追加する」を参照。

### 5.2 夜間の自動停止

毎日 **23:00 JST**（cron は UTC で `0 14 * * *`）に `production-nightly`（承認なし）で停止する。手動 stop と同じく **Cloud Run → Cloud SQL** の順で、minScale が 0 より大きいサービスだけ更新する。DB が既に停止していて backend の更新が必要なときだけ、一時起動して `RUNNABLE` を待つ。夜間停止を止める場合は、この workflow の schedule を外す（手動の start / stop は残す）。**朝の自動起動は無い。** 夜間停止のあとは、軍曹が `start` を押す（または Deploy app を実行する）まで DB は止まったままになる。

### 5.3 再開

1. Actions → **Start / Stop app** → Run workflow → `action: start`（DB だけ起動）。
2. 必要なら **Deploy app** を実行（停止したままでも deploy が DB を起動して待つ）。

### 5.4 公開時の認証確認（#123 / #141 / #142 は解決済み）

現在の運用は、**backend を Cloud Run で公開**してアプリの鍵で守り、**front は非公開**のまま `gcloud run services proxy` で確認する構成です（#161/#162 で公開フラグを front/backend に分離、#149 で認証用の秘密を配線済み）。

backend を公開する理由: 家の recognition・中継役は Cloud Run の IAM トークンを持たず、アプリの鍵（`X-API-Key` / `X-Relay-Token`）だけで backend を呼ぶ。front の proxy は ID トークンに依存しない構成で、backend を IAM で閉じると `/api/*` が 401 になる（初回配備のスモークで確認）。backend はセッション（`/api/*`）・`X-API-Key`（`/internal/detections`）・`X-Relay-Token`（`/api/relay/*`）が無いリクエストを 401 にするので、公開してもアプリの中身は鍵で守られる。front はログイン画面を配るだけで、一般公開する必要はない。

デプロイ前に確認する:

- [ ] GitHub vars の `BACKEND_ALLOW_UNAUTHENTICATED` が `true`、`FRONT_ALLOW_UNAUTHENTICATED` が `false`（Terraform は `backend_allow_unauthenticated = true` / `front_allow_unauthenticated = false`。サービスごとに独立している）
- [ ] `admin-password` / `admin-session-secret` / `internal-api-key` / `relay-token` の版を Secret Manager に入れた（Tuya は実機モードだけ）
- [ ] 画面ログインのパスワードを決め、`admin-password` に入れた

デプロイ後に確認する:

- [ ] front の proxy（`http://127.0.0.1:18080`）を開くとログイン画面。ログイン後にダッシュボードと操作ログが表示される
- [ ] 未ログインで `front/api/cameras` が 401（front の proxy 経由）
- [ ] `POST /internal/detections` が鍵なしで 401、`X-API-Key` 一致で 200
- [ ] `POST /api/relay/ir/commands/claim`（本文 `{"controllerId":"main-ir"}`）がトークンなしで 401、`X-Relay-Token` 一致で 200
- [ ] 家の recognition と中継役が、backend の URL とそれぞれの鍵で動く

この2つの API は `POST` と `Content-Type: application/json` が必要（本文なし・空 JSON は 400、鍵違いは 401）。確認例（`BACKEND_URL` は backend の URL）:

```bash
curl -fsS -X POST "${BACKEND_URL}/internal/detections" \
  -H "Content-Type: application/json" -H "X-API-Key: ${INTERNAL_API_KEY}" \
  -d '{"event_id":"deploy-check-1","camera_id":"smoke-test-camera","motion_code":"SMOKE_TEST_UNBOUND","confidence":0.5,"detected_at":"2026-01-01T00:00:00Z"}'

curl -fsS -X POST "${BACKEND_URL}/api/relay/ir/commands/claim" \
  -H "Content-Type: application/json" -H "X-Relay-Token: ${RELAY_TOKEN}" \
  -d '{"controllerId":"main-ir"}'
```

検出の例は未登録のカメラ・モーションなので実機は動かず、操作ログに FAILED が1行残る。

スモークテスト（§5.5）で、ログイン・401・検出と記録をまとめて確認できます。

### 5.5 配備後のスモークテスト（1コマンド）

配備直後に、front / backend の `/api/healthz`、front 経由のログイン・管理 API 401・操作ログ、操作を起こさない試験イベントの受理と記録をまとめて確認できます。ライブ表示を有効にした環境では `--require-preview` も付けると、視聴トークンの発行まで確認できます（付けないと「未確認（任意）」のまま）。結果は OK / NG / 未確認 の表で表示され、NG があれば終了コード 1 になります。使い方の詳細は `scripts/smoke/README.md`。

```bash
# 端末1・端末2（Cloud Run を一般公開していない場合）。Listening を確認してから次へ
gcloud run services proxy remo-trace-front --region asia-northeast1 --port 8081
gcloud run services proxy remo-trace-backend --region asia-northeast1 --port 8082

# 端末3: 値は SMOKE_* 環境変数から読ませる（コマンドラインに実値を書かない）
export SMOKE_ADMIN_PASSWORD
export SMOKE_INTERNAL_API_KEY
# ライブ表示が無効な環境では --require-preview を外す（付けると 503 で NG）
python3 scripts/smoke/smoke_test.py \
  --front-url http://127.0.0.1:8081 \
  --backend-url http://127.0.0.1:8082 \
  --require-preview
```

- ライブ表示が有効な環境（§6.13）では `--require-preview` を付けます。ログイン済みで `POST /api/preview/token` が 200、`url` が `wss://` で始まり、`ttlSeconds` が正の値になることを確認します。503（`PREVIEW_WS_URL` や認識の公開設定の漏れ）は NG です。ライブ表示が無効な環境では外します（付けたままだと 503 で NG）。付けない場合は「未確認（任意）」で、既存の合格条件は変わりません。
- 認証が無効なローカルでは視聴トークンが発行されないため、`--require-preview` を付けても「未確認」になります。トークンの確認は認証ありの配備環境で行います（`scripts/smoke/README.md` と同じ）。
- ログイン・管理 API・操作ログはブラウザと同じ **front 経由**で確認します（front の proxy が壊れていれば NG）。
- 外部 URL は HTTPS のみ受け付けます（localhost / 127.0.0.1 だけ HTTP 可）。`--id-token` は front にだけ付け、backend へは転送しません。
- ローカルの compose でも同じコマンドで実行できます（`--front-url http://127.0.0.1:5173 --backend-url http://127.0.0.1:8080`）。認証が無効なローカルは、意図した検証として `--allow-auth-disabled` を付けた場合だけ「未確認」になります。付けない場合は NG です。認証が有効なのに `SMOKE_ADMIN_PASSWORD` が無い場合も NG です。
- 検出イベントは未登録のカメラ・モーション（`smoke-test-camera` / `SMOKE_TEST_UNBOUND`）で送り、実在する紐付けを動かしません（rejected + FAILED ログのみ）。
- `--stop-start` を付けた場合だけ、Cloud SQL の停止→起動と healthz の復帰も確認します。**DB が一時停止し課金・利用に影響する**ため、軍曹が明示した場合だけ実行してください（担当は実行しません）。停止は `activation-policy=NEVER`（Cloud SQL は停止しても `RUNNABLE` を返すため `settings.activationPolicy` で判定）、起動は `ALWAYS` です。停止中に backend の healthz が 503 かつ本文が `storage is unavailable` になることも確認します（通信断・401・汎用の 503 は停止の証拠にしません）。失敗時は元の設定へ戻し、戻せない場合は手動対応を表示します。
- 秘密の実値・ID トークンは保存しません。

## 6. 認識のクラウド化（任意）

設計と費用の根拠は `docs/cloud-recognition.md`。使うときだけ有効にする。

### 6.1 有効にする条件

- 認識の WebSocket 入力（#196）と GL ライブラリ（#200）、infra/workflow（#201）が `main` に入っている。
- `recognition-ingest-keys`（kid 一覧 JSON）の版を Secret Manager に入れた（§3.3）。旧 `recognition-ingest-secret` は移行・ロールバック用に残してよいが、初回配備では使わない。
- **認識のイメージを Artifact Registry に push 済み**（Cloud Run は作成時にイメージを要求する。#201 の後に下の手順で push する）。
- 家のカメラ中継（`home-camera`）を起動できる（#3 / #190）。カメラは家の LAN から届くこと。
- 実機での動作・処理速度は、配備後の測定（#4）まで**未確認**。
- 2026-12-03 時点で認識サービスは**未配備**（`RECOGNITION_ENABLED=false`）で、稼働中の利用者はいない。初回配備は **HMAC 専用**とする。

### 6.2 Terraform と GitHub の設定

`infra/terraform.tfvars`:

```hcl
recognition_enabled                = true
# 家のカメラ中継は IAM トークンを持たないため公開する。守りは HMAC トークン。
# 旧 X-API-Key（allow_legacy_key=true）とは同時に設定できない。
recognition_allow_unauthenticated  = true
recognition_allow_legacy_key       = false
recognition_cpu                    = "2"     # GitHub の RECOGNITION_CPU と同じ値
recognition_memory                 = "4Gi"   # GitHub の RECOGNITION_MEMORY と同じ値
recognition_timeout_seconds        = 3600    # GitHub の RECOGNITION_TIMEOUT_SECONDS と同じ値
recognition_camera_id              = "cloud-camera"
```

#### apply の前にイメージを push する

Cloud Run の作成にはイメージが必要なため、`recognition_enabled = true` で apply する前に push する（#196・#200 が main に入っている状態でビルドする）。

リポジトリのルートで実行する（Terraform は `infra/` にあるため `-chdir` を使う）。

```bash
REPO="$(terraform -chdir=infra output -raw artifact_repository)"
TAG="$(git rev-parse --short HEAD)"     # 任意。Terraform の image_tag と合わせる
docker build -t "${REPO}/recognition:${TAG}" ./recognition
docker push "${REPO}/recognition:${TAG}"
```

- Terraform の既定は `recognition:<image_tag>`（`image_tag` の既定は `latest`）。別のタグにした場合は `recognition_image = "<REPO>/recognition:<TAG>"` を `terraform.tfvars` に指定する。
- 既存のイメージを使う場合も、`recognition_image` にそのイメージを指定する（存在しないタグだと apply が失敗する）。

`terraform apply` の後、`terraform output recognition_url` で URL を確認する。

GitHub の vars（§2.6）:

- `RECOGNITION_ENABLED=true`（false の間は deploy が認識を作らない）
- `RECOGNITION_ALLOW_UNAUTHENTICATED=true`（家のカメラ中継から接続する場合）
- `RECOGNITION_ALLOW_LEGACY_KEY=false`（公開＋旧鍵は不可。移行は §6.8）
- `RECOGNITION_SERVICE_NAME`・`RECOGNITION_CAMERA_ID`・`RECOGNITION_CPU`・`RECOGNITION_MEMORY`・`RECOGNITION_TIMEOUT_SECONDS`（Terraform と同じ値。1〜3600）

秘密は deploy が Secret Manager から参照する（値は GitHub に置かない）。

### 6.3 deploy と確認

**Deploy app** を実行する。認識は backend・front の後に配備され、min 0 で待機する。

Cloud Run の外から `/healthz` を直接叩く確認はしない（Cloud Run の入口では 404 になる。#175）。代わりに、サービスの Ready 状態とログで起動を確認する。

```bash
gcloud run services describe remo-trace-recognition \
  --region asia-northeast1 \
  --format='value(status.url,status.conditions[0].type,status.conditions[0].status)'
# 例: https://remo-trace-recognition-xxxx.a.run.app  Ready  True

gcloud run services logs read remo-trace-recognition \
  --region asia-northeast1 --limit 50
```

- 起動していれば `Ready=True` になる。`Recognition` のログに WebSocket の待受が出る。
- サービスが持つパスは `/healthz`・`/ws/frames`・`/preview` の3つ。家のカメラ中継は `/ws/frames` に接続し、ライブ表示（§6.13）のブラウザは `/preview` に接続する（`PREVIEW_ENABLED` が無効なときは 404）。

家のカメラ中継の送信先は **`wss://<認識の URL>/ws/frames`**。Cloud Run の URL は `https://` なので、WebSocket は `wss://` に読み替える。

#### クラウド認識の camera_id（#298）

クラウド認識は検出イベントに `RECOGNITION_CAMERA_ID`（既定 `cloud-camera`）を付けて backend に送る。backend は cameras に無い、または無効な camera_id を `camera is not registered or enabled` で拒否する。既定の `cloud-camera` は migration 010 で登録される（backend の起動時に適用。既存のデモカメラは変更しない）。

家のカメラ中継からジェスチャを送り、画面の操作ログで次を確認する。

- **Status** 列が「成功」（API の `status` は `SUCCESS`）。「失敗」なら `FAILED`。
- **Motion** 列がジェスチャ名（例: 右手上げ。API は `motionName`、空なら `motionCode`）。
- **Action** 列が紐づけた操作（例: プラグA オン）。
- **Camera** 列が「クラウド認識」（API は `cameraName`）。

失敗したときは、まずログの行を開き（Log Detail）、**Error Message** が `camera is not registered or enabled` であることを確認する。このエラーのときだけ、次の順で切り分ける（他のエラーでは行わない）。

1. 対象イベントの **Camera** が `cloud-camera` であること、`GET /api/cameras` が 200 で返ることを確認する。前回の検出ではなく、いま送った検出の Event ID・時刻が最新のログに出ていることも確認する。front の proxy にログインしたブラウザの開発者ツール（Console）で次を実行し、`cameras` に対象 ID があるか、`isEnabled` を見る。

   ```js
   await (await fetch("/api/cameras")).json()
   ```

2. 対象 ID の行が無い場合: 既定 `cloud-camera` なら、まず backend を配備し、起動時に migration 010 が適用されたことを確認する（通常の手順）。それでも無い場合、または既定以外の ID の場合だけ、対象 ID を登録する。DB に接続できる手段（Cloud SQL Studio など）で下の SQL を実行するか、新しい migration を追加する（下の SQL は `cloud-camera` の例。別 ID は読み替える）。

   ```sql
   INSERT INTO cameras (id, name, location)
   VALUES ('cloud-camera', 'クラウド認識', 'クラウド')
   ON CONFLICT (id) DO NOTHING;
   ```

3. 行があり `isEnabled: false`: そのカメラを運用上有効にする意図がある場合だけ有効化する。**意図的に無効にしている行は変更しない。** migration 010 は `ON CONFLICT (id) DO NOTHING` なので、再実行しても既存行は有効にならない。

   ```sql
   UPDATE cameras SET is_enabled = true WHERE id = 'cloud-camera';
   ```

4. 行があり `isEnabled: true`: 同じ backend・同じ ID なら camera の検査は通る（migration 010 の適用履歴には依存しない）。まだ拒否される場合は、認識が実際に送っている `CAMERA_ID` と送信先 `GO_API_URL` を確認し、手順1で確認した ID・backend と照合する（別の backend や別の CAMERA_ID に送っている可能性）。値は最後に deploy / apply した方が反映されるので、GitHub vars と Terraform の設定も確認する。

   ```bash
   gcloud run services describe remo-trace-recognition --region asia-northeast1 --format=json \
     | jq -r '.. | objects | select(.name? == "CAMERA_ID" or .name? == "GO_API_URL") | "\(.name)=\(.value)"'
   gcloud run services describe remo-trace-backend --region asia-northeast1 --format='value(status.url)'
   ```

    `GO_API_URL` のホスト部分が backend の URL と同じで、`CAMERA_ID` が対象 ID と同じかを確認する。

motion_name や Action が空のときは、モーションの紐づけ（画面の設定）を確認する。検出の通しは §6.4 のカメラ中継を起動して行う。

### 6.4 家のカメラ中継

家の PC で `home-camera`（#3 / #190 / PR #199）を起動する。必須の環境変数は `CAMERA_URL`・`CLOUD_WS_URL`・`CLOUD_TOKEN_KID`・`CLOUD_TOKEN_SECRET`。**初回配備は HMAC 専用**で、旧 `CLOUD_API_KEY` は使わない。

起動の詳細は [`home-camera/README.md`](../home-camera/README.md)（#199 のマージ後に有効）を参照する。環境変数を export して実行する例:

```bash
export CAMERA_URL="http://<ESP32 カメラ>/stream"
export CLOUD_WS_URL="wss://<認識の URL>/ws/frames"
# HMAC トークン。kid と secret は recognition-ingest-keys の1組と同じにする。
# secret はコマンドラインに書かない（履歴に残る）。read -rsp で入力して export する。
export CLOUD_TOKEN_KID="<kid>"
read -rsp "CLOUD_TOKEN_SECRET: " CLOUD_TOKEN_SECRET; echo
export CLOUD_TOKEN_SECRET
# 既定のまま始める（15 fps・640x480・q70）。fps は下げない:
# 現行の手本・TARGET_FPS=15・WINDOW_FRAMES=30 に合わせているため
# export TARGET_FPS=15
# export MAX_WIDTH=640 MAX_HEIGHT=480 JPEG_QUALITY=70

# README のとおり cd home-camera → venv → pip install -e '.[dev]' の後で起動する
home-camera
```

- 起動ログで「接続」「送信フレーム数」「切断時の再接続」を確認する。
- 中継は HMAC を設定すると `Authorization: Bearer` だけを送り、旧 `X-API-Key` は送らない。
- 同時接続は 1 本だけ。2 本目は 429 になるので、同じ鍵で二重に起動しない。
- 接続すると Cloud Run が 0 台から起動する。初回はモデルの読み込みで数十秒かかることがある（**未確認**）。
- `home-camera` の起動手順は [`home-camera/README.md`](../home-camera/README.md) を参照する。常駐化（systemd など）の手順はまだ整備していない（`docs/HOME-RUNTIME.md` は家の認識・赤外線の中継向けで、カメラ中継は対象外）。

### 6.5 起動と停止

- 接続が無いときは min 0。家のカメラ中継が接続したときだけ起動する。
- WebSocket は **30 分**で正常終了（コード 1000）し、中継が新しいトークンで自動再接続する。Cloud Run のリクエストタイムアウトが既定（60 分、`recognition_timeout_seconds` / `RECOGNITION_TIMEOUT_SECONDS` = 3600）なら、30 分の方が先に切れる。
- **Start / Stop app** の `stop` は認識も min 0 にする。ただし WebSocket が開いている間はインスタンスが残り課金されるため、**止めるときは家のカメラ中継も止める**。
- 完全に止める場合は Cloud Run サービスを削除する（deploy で再作成）。`deletion_protection` に注意。

### 6.6 費用

- WebSocket が開いている間はインスタンス課金。2 vCPU / 4 GiB で約 **$0.16/時**。
- 無料枠（240,000 vCPU 秒・450,000 GiB 秒/月）を超えた分だけ。月 31 時間程度までは無料枠内（他の Cloud Run 利用と合算）。
- 詳細と計算は `docs/cloud-recognition.md` §4。

### 6.7 HMAC 鍵のローテーション（止めない）とロールバック

前提: `docs/security-cloud-recognition.md` §2.1・§6.2。有効な kid の一覧は Secret Manager `recognition-ingest-keys` の JSON `{kid: secret}`。値はリポジトリ・チャット・この文書に書かない。認識は `/etc/recognition-keys/keys.json` を読み、失効は一覧から kid を外す。

#### 現行を残したまま次期 kid を追加する

1. 次期 kid を追記する（例: `k1` を残して `k2` を足す）。スクリプトが kid を検証し、最新の一覧に追記して、秘密を権限 600 のファイルに書く。値は画面に出ない。

   ```bash
   bash scripts/cloud/register-recognition-keys.sh --kid k2 --add
   bash scripts/cloud/register-recognition-keys.sh --verify --kid k2
   ```

   別プロジェクトでは、登録と確認の両方に `--project <ID>` を付ける。詳細は [scripts/cloud/README.md](../scripts/cloud/README.md)。

2. 認識に反映する。設計では最大 60 秒で読み直すが、**ボリュームの反映遅延は未確認**。急ぐ場合は **Deploy app** で新しいリビジョンを作る（`RECOGNITION_ENABLED=true`）。
3. 家のカメラ中継を次期 kid に切り替える。`CLOUD_TOKEN_KID=k2` とし、`CLOUD_TOKEN_SECRET` には `recognition-token-secret-k2.txt` の中身（改行なし）を設定する。設定後にファイルを削除する。接続ログで成功を確認する。
4. 旧 kid を一覧から外す。失効には専用オプションが無いため、最新の一覧から旧 kid を削除して新しい版を追加する。次の例は `k1` を外す（`KID_TO_REMOVE` を変える）。**値を表示せず、`umask 077`・権限 600・末尾改行なし**で扱う。

   ```bash
   (
     set -euo pipefail
     umask 077
     PROJECT_ID=""   # 登録時と同じプロジェクト。既定プロジェクトなら空のまま
     project_args=()
     if [ -n "${PROJECT_ID}" ]; then project_args=(--project "${PROJECT_ID}"); fi
     keys_file="$(mktemp)"
     trap 'rm -f "${keys_file}"' EXIT
     gcloud "${project_args[@]}" secrets versions access latest \
       --secret=recognition-ingest-keys > "${keys_file}"
     chmod 600 "${keys_file}"
     KID_TO_REMOVE=k1 python3 -c '
   import json, os, sys
   data = json.load(open(sys.argv[1], encoding="utf-8"))
   if not isinstance(data, dict) or not data:
       raise SystemExit("鍵一覧が空、または JSON オブジェクトではありません。中止します。")
   kid = os.environ["KID_TO_REMOVE"]
   if kid not in data:
       raise SystemExit("指定した kid は一覧にありません。何も変更しません。")
   data.pop(kid)
   if not data:
       raise SystemExit("最後の kid は削除できません。先に次の kid を追加してください。")
   with open(sys.argv[1], "w", encoding="utf-8") as f:
       f.write(json.dumps(data, separators=(",", ":")))
   ' "${keys_file}"
     gcloud "${project_args[@]}" secrets versions add recognition-ingest-keys \
       --data-file="${keys_file}"
   )
   ```

   `PROJECT_ID` は登録時と同じ値にし、`access` と `add` の両方に付ける。この `access` から `add` までの区間は、他の端末・Cloud Shell・手動の鍵更新と並行しない（スクリプトのロックとは別）。取得に失敗した場合は `set -e` で版を追加しない。空・不正な JSON、最後の1件を消す操作、**対象の kid が一覧に無い場合**も `python3` の検査で止まり、版は追加されない。手作業で編集する場合も、kid の形式（`[a-z0-9]{1,16}`）・`umask 077`・権限 600・末尾改行なしを守る。追加と確認はスクリプトを推奨する。

5. 確認: 次期 kid で接続できる、旧 kid の新規接続が 401、旧 kid の既存接続が 4401 で閉じる（Cloud Run のログ）。

#### ロールバック（鍵を切り替える必要があるとき）

- **失効した kid と秘密は元に戻さない。** 戻す必要がある場合は、新しい kid（例 `k3`）を `bash scripts/cloud/register-recognition-keys.sh --kid k3 --add` で追加し、`--verify --kid k3` で確認して、家の `CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET` を新しい値に更新する。
- 一覧を手作業で編集する場合は、kid の形式（`[a-z0-9]{1,16}`）・`umask 077`・権限 600・末尾改行なしを守る。
- 直前の Cloud Run リビジョンに戻す場合は `gcloud run services update-traffic`（§8.1）。ただし Secret の版は戻らない。鍵一覧も巻き戻さず、失効済みの kid を戻さない（古いリビジョンも同じ Secret を読む）。
- 失効した kid の秘密は Secret Manager の版履歴に残るが、再使用しない（確認するときも値を画面に出さない）。

### 6.8 旧 X-API-Key からの移行（#232）

前提: #230（HMAC 検証）・#231（infra/deploy）・#234（home-camera の発行）。移行は `RECOGNITION_ALLOW_LEGACY_KEY`（Terraform は `recognition_allow_legacy_key`、GitHub vars は `RECOGNITION_ALLOW_LEGACY_KEY`）で制御する。**既定は false**。値はリポジトリ・チャット・この文書に書かない。

**制約**: 旧 `X-API-Key` を許す間は、認識サービスを公開しない。`RECOGNITION_ALLOW_LEGACY_KEY=true` と `RECOGNITION_ALLOW_UNAUTHENTICATED=true` の同時設定は、Terraform の precondition と Deploy app が拒否する（設計 §2.1 の段階1はローカル・模擬環境だけ）。

**設計判断（2026-12-03、アル）**: 認識サービスは未配備（`RECOGNITION_ENABLED=false`）で稼働中の利用者はいない。無停止は**既存の稼働環境の切替**に求め、**新規・展示前の配備は短い中断を許容**する。中断時間は**未計測**で、実配備後に計測値を記録する。旧鍵の併用は**既存の非公開環境の移行だけ**に残し、公開中は併用しない。

#### ローカル・模擬環境（段階1: 両方を受け付ける）

- compose など公開しない環境で `RECOGNITION_ALLOW_LEGACY_KEY=true` にし、HMAC と旧 `X-API-Key` の両方が通ることを確認する。
- 通し試験（`scripts/recognition-e2e/`）は HMAC 経路で backend まで届くことと、切替後に正しい旧鍵が 401 になることを確認する。

#### 本番の切替（HMAC のみで公開。短い停止を許容する）

**重要**: HMAC を設定した中継は `Authorization: Bearer` だけを送り、旧 `X-API-Key` は送らない。公開サービスでは旧鍵と HMAC を併用できないため、切替の前後どちらでも短時間 401 になる。停止できる時間に、deploy と中継の再起動を続けて行う。

1. `recognition-ingest-keys` に有効な kid を入れる（§6.7）。
2. home-camera の `.env` に `CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET` を書く（まだ再起動しない）。
3. GitHub vars を `RECOGNITION_ALLOW_LEGACY_KEY=false`、`RECOGNITION_ALLOW_UNAUTHENTICATED=true` にして **Deploy app**。HMAC のみの公開サービスになり、旧 `X-API-Key` は 401、Cloud Run の `WS_API_KEY` 参照も外れる。
4. すぐに home-camera を再起動し、新しいトークンで接続させる。
5. Cloud Run のログで HMAC（Bearer）接続と、検出が backend に届くことを確認する。失敗したらロールバックへ。
6. 家の `CLOUD_API_KEY` を削除する。`recognition-ingest-secret` はロールバックの必要がなくなるまで残す（値は必要なら無効化する）。

影響: 3 の deploy 完了から 4 の再起動までの間、中継が旧鍵を送るため 401 になり認識が止まる。Cloud Run の起動待ちも含む。**中断時間は未計測**（実配備後に記録する）。新規・展示前はこの短い中断を許容し、展示中は避ける。既存の稼働環境では、事前に手順を検証して中断を最小化する。

#### ロールバック

- **原則**: HMAC 専用のまま直す。kid / secret の不一致を直して新しいリビジョンを deploy する（公開＋旧鍵の組み合わせは作らない）。
- **旧鍵を受理する版へ戻す場合**: 次の順で行う。**手動の traffic 切替は配備側（Terraform / Deploy app）のガードの対象外**なので、順序を守る。
  1. `recognition_allow_unauthenticated=false`（GitHub vars は `RECOGNITION_ALLOW_UNAUTHENTICATED=false`）に変更し、**Deploy app**（または同等の IAM 変更）で公開を解除する。
  2. `gcloud run services get-iam-policy remo-trace-recognition --region <region>` で `allUsers` が無いことを確認する。
  3. `gcloud run services update-traffic ...` で旧鍵を受理する版へ traffic を戻す。
  4. 非公開のまま `gcloud run services proxy` など運用者の経路で動作を確認する。家の中継は接続できない。
  5. 非公開のまま HMAC 専用版（`RECOGNITION_ALLOW_LEGACY_KEY=false`）を deploy する。**旧版へ traffic を固定した状態では、deploy だけでは振り分けは戻らない**ため、`gcloud run services update-traffic remo-trace-recognition --region <region> --to-revisions=<HMAC版>=100`（または `--to-latest`）で全 traffic を HMAC 版へ向ける。
  6. `gcloud run services describe remo-trace-recognition --region <region> --format='value(status.traffic)'` で、旧版への配分が 0% であることを確認する。旧版への公開経路が残らないことを確認してから `--allow-unauthenticated` で公開する。公開のまま旧鍵受理の版へは戻さない。
  Terraform で IAM を管理している場合は `recognition_allow_unauthenticated=false` と一致させる（apply で `allUsers` が戻らないようにする）。
- 旧鍵の版を無効化済みなら、新しい値を `recognition-ingest-secret` に追加し、家の `CLOUD_API_KEY` を同じ値へ更新する。ただし公開＋旧鍵は不可なので、HMAC の復旧を優先する。
- traffic を戻すと Secret の参照も旧リビジョンのものに戻る。新しいリビジョンで外した `WS_API_KEY` は、ロールバック中だけ復活する。

### 6.9 失敗したときの確認点

| 症状 | 確認点 |
|---|---|
| 中継が 401（invalid token） | HMAC は kid が `recognition-ingest-keys` にあり秘密が一致するか。改行が混ざっていないか（§3.3・§6.7）。初回配備は `CLOUD_TOKEN_KID` / `CLOUD_TOKEN_SECRET` を使う。旧 `CLOUD_API_KEY` は既存の非公開環境の移行中だけ |
| 中継が 429 | 既に別の中継が接続していないか（同時 1 接続）。前のプロセスが残っていないか |
| 接続できない・タイムアウト | `RECOGNITION_ENABLED=true` か、`recognition_allow_unauthenticated` / `RECOGNITION_ALLOW_UNAUTHENTICATED` が true か、URL が `wss://` か。0 台からの起動待ちの可能性 |
| サービスが起動しない | `gcloud run services describe` の conditions が `Ready=True` か、ログにエラーが無いか（外部からの `/healthz` 確認は 404 になるため使わない）。`RECOGNITION_ENABLED=true` か |
| 接続するが検出が出ない | 中継の fps・解像度、Cloud Run のログ（フレーム受信・モデル読み込み）、backend の `/internal/detections` が 401 でないか（`GO_API_KEY`）、`CAMERA_ID` とモーションの紐付け |
| しばらくすると切れる | 30 分のセッション上限で正常終了（コード 1000）し、中継が新しいトークンで再接続する。中継の再接続ログを確認。30 分未満で切れる場合は、設定済みの Cloud Run リクエストタイムアウト（`recognition_timeout_seconds`、アプリ側の30分上限とは別）も確認する |
| 認識が再起動を繰り返す | Cloud Run のログで OOM・起動プローブ・モデル読み込みを確認。CPU / メモリを上げる（`recognition_cpu` / `recognition_memory`） |

### 6.10 展示中の backend 台数（min 1 / max 1）

ログの SSE は backend のプロセス内 `LogHub` で配信するため、複数台だと保存側と SSE の接続先が別になり届かない。展示中は backend を **min 1 / max 1** にして、即時反映とコールドスタート対策を両立する。

1. `terraform.tfvars` に次を入れて `terraform apply` する。

   ```hcl
   backend_min_instances = 1
   backend_max_instances = 1
   ```

2. GitHub vars を `BACKEND_MIN_INSTANCES=1`、`BACKEND_MAX_INSTANCES=1` にして **Deploy app** を実行する。
3. 確認: 最新リビジョンの annotations を見る。

   ```bash
   latest_revision="$(gcloud run services describe remo-trace-backend \
     --region asia-northeast1 --format='value(status.latestCreatedRevisionName)')"
   gcloud run revisions describe "${latest_revision}" --region asia-northeast1 \
     --format='value(metadata.annotations)' | tr ';' '\n' \
     | grep -E 'autoscaling\.knative\.dev/(min|max)Scale'
   ```

   `autoscaling.knative.dev/minScale=1` と `maxScale=1` を確認する。

4. **停止後の復帰**: 夜間の自動停止（23:00 JST）と手動 `stop` は backend を min 0 にする（max は変えない）。手動 `start` は Cloud SQL だけを起動する。展示中に停止したあとは、次の順で戻す。

   1. Cloud SQL を起動し、`activationPolicy=ALWAYS` かつ `state=RUNNABLE` を待つ。**Start / Stop app** の `action: start`、または次を実行する。

      ```bash
      CLOUD_SQL_INSTANCE="remo-trace-db"
      gcloud sql instances patch "${CLOUD_SQL_INSTANCE}" --activation-policy=ALWAYS --quiet
      gcloud sql instances describe "${CLOUD_SQL_INSTANCE}" \
        --format='value(settings.activationPolicy,state)'   # ALWAYS かつ RUNNABLE を確認
      ```

      停止中でも `state` は `RUNNABLE` のことがあるため、`activationPolicy` も見る。

   2. backend を 1 / 1 に戻す。**Deploy app**（GitHub vars 1 / 1）は DB の起動も待つため、これ1回でもよい。Cloud Run だけを戻す場合は、DB が `activationPolicy=ALWAYS` かつ `state=RUNNABLE` になってから次を実行する。

      ```bash
      gcloud run services update remo-trace-backend --region asia-northeast1 \
        --min-instances=1 --max-instances=1 --quiet
      ```

   朝に自動で戻したい場合は、夜間停止を止めるか、展示用の起動操作を別途用意する（現状は朝の自動起動なし）。

5. **展示後**は、`terraform.tfvars` と GitHub vars を `0` / `3` に戻し、`terraform apply` と **Deploy app** を実行する（費用と可用性を通常に戻す）。

- 画面のログ再取得は 5 秒のまま。リビジョン切替中は旧新が並び、SSE が届かない場合があるため、その間の遅れを約 5 秒に抑える保険です。**表示の最大時間を保証するものではありません。**
- Cloud Run の上限はリビジョンごとです。旧リビジョンが最大 3 台のまま切り替えると、一時的に合計 4 台になり得ます。

### 6.11 赤外線（ESP32 IR）を home-relay 経由にする

クラウドの backend は家の ESP32 IR に直接届かないため、既定で `IR_RELAY_MODE=true` にする。このとき ESP32 IR の命令は backend のキューに保存され、home-relay が取得して送信する。`IR_CONTROLLER_URL` / `IR_CONTROLLER_API_KEY` は不要（クラウドに赤外線の鍵を置かない）。

- Terraform: `ir_relay_mode = true`（既定）。GitHub vars: `IR_RELAY_MODE=true`（未設定時 `true`）。**Deploy app** が backend に渡す。
- ローカルで直接送る場合だけ `IR_RELAY_MODE=false` と `IR_CONTROLLER_URL` / `IR_CONTROLLER_API_KEY` を設定する（従来どおり）。
- 確認: 画面の赤外線状態が「クラウドからは直接使えません（home-relay 経由）」と出る（赤い not configured ではない）。IR ボタンを実行すると「中継役のキューに保存しました」と出て、操作ログに成功が残る（送信完了の表示とは区別される）。
- 実際の送信は home-relay のログで1件ずつ確認する（`journalctl -u remo-home-relay`）。成功は `sent command <id>`、失敗は `failed to send command <id>: ...`。`executed N command(s)` は送信失敗でも出るため、成否の判定に使わない。**確認のために手動で claim しない**（home-relay より先に命令を消費してしまう）。

#### クラウド画面からの赤外線学習（#304）

`IR_RELAY_MODE=true` でも、画面の「ボタンを登録」から学習できます。学習の start/status/stop は backend のキューに載り、home-relay が ESP32 の学習 API を呼びます。赤外線の鍵はクラウドに置きません。

1. home-relay と ESP32 IR を起動する（`IR_RELAY_MODE=true`）。
2. 画面のデバイス詳細 →「ボタンを登録」→ 待ち時間（60秒推奨）→「学習を開始」。
3. 画面は1秒間隔で状態を確認します。リモコンのボタンを ESP32 の受信機に向けて押す。
4. 受信したら名前と送信回数を入れて「保存」。登録済みボタンを押すと「中継役のキューに保存しました」と表示され、操作ログに記録されます（送信完了の表示ではありません）。
5. home-relay のログで `sent command <id>`、操作ログで `SUCCESS` を確認する。実機が動かないときは home-relay のログと ESP32 の接続を確認する。
- 学習がタイムアウトした場合は再試行できます。home-relay が動いているか、ESP32 が学習モードに入れるかを確認してください。
- **LEDテスト（`/api/appliances/:id/ir/test`）は中継モードの対象外**です。この API は直接接続の ESP32 を前提としており、キューの命令種別に LED テストがないためです。画面では「中継モードではLEDテストは未対応」と表示します（学習と登録済みボタンの送信は使えます）。
- 中継役が動いていないとキューに溜まる。画面が「キューに保存」でも実際には送信されないため、home-relay の稼働と送信結果を確認する。

### 6.12 認識から赤外線送信までの遅延（計測と短縮）

ジェスチャ認識から ESP32 の送信完了までの遅延を、次の区間で測る。時刻はすべて UTC。

| 区間 | 意味 | 計測するログ |
|---|---|---|
| 検出→保存 | 認識イベントの `detected_at` から IRCommand を保存するまで | backend `detectToQueueMs` |
| 保存→claim | 保存から home-relay が取得するまで | backend `queueWaitMs` |
| claim→送信開始 | claim の応答を受けてから ESP32 へ送る直前まで | home-relay `claimToStartMs` |
| 送信開始→端末の応答完了 | ESP32 の API 呼び出しの所要時間 | home-relay `sendMs` |
| 送信完了→結果報告 | 初回の `/result` 呼び出しの時間。再送待ちは含まない | home-relay `reportMs` |

**評価に使う区間（issue #308 の「通常時平均1秒以内」）は、検出→端末の送信完了**:
`detectToQueueMs + queueWaitMs + claimToStartMs + sendMs`。`reportMs` と backend の `reportDelayMs` は含めない（結果報告の遅れ・再送は操作の遅れではない）。

`claimToStartMs` は home-relay が claim の応答を受けてから測る。backend の `queueWaitMs` は backend が取得した時刻までなので、**取得してから応答が家に届くまでの通信時間はこの式に含めない近似**になる（通常会場の回線で数十ms程度。正確に測るには backend の `claimedAt` と home-relay の受信時刻を突き合わせる）。#312 以降、`claimedAt` は「取得対象が確定した後」（ストアの呼び出しが戻った後）の時刻で、DB の往復時間を含む。保存と claim がコントローラー単位のロックを取り合っても `queueWaitMs` は負にならない。

backend の構造化ログ（Cloud Logging では JSON）に、命令 ID ごとに次を出す。

- `ir command claimed`: `commandId`, `commandType`, `actionId`, `attempt`, `detectedAt`, `createdAt`, `claimedAt`, `queueWaitMs`, `detectToQueueMs`
- `ir command send start`: `commandId`, `attempt`, `startedAt`
- `ir command result received`: `commandId`, `attempt`, `success`, `createdAt`, `startedAt`, `reportedAt`, `reportDelayMs`, `dispatchMs`

`ir command result received` は backend が `/result` を受けた時刻で、ESP32 の送信時間ではない。再送された結果は遅れて届くため、端末の送信時間には使わない。`reportDelayMs` は「送信開始の報告から結果報告を受けるまで」で、端末送信・通信・報告の再送待ちを全部含む。再送込みの報告区間を見るときはこの値を使う（home-relay の `reportMs` は初回の試行だけ）。

home-relay のログには、実行した命令ごとに次を出す（同じ行に `commandId` と `attempt` を入れるので、再取得や再送と混ざらない）。

```
command timing <commandId> attempt=<n> claimToStartMs=<n> sendMs=<n> reportMs=<n>
```

学習命令にも同じログが出る（検出時刻が無いので `detectedAt` / `detectToQueueMs` は出ない）。手動実行も `detectedAt` は出ず、保存時刻から測る。

確認例（直近10分）:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND textPayload:"ir command"' \
  --limit 50 --format json
# 構造化ログの場合は jsonPayload.msg で絞る
gcloud logging read 'resource.type="cloud_run_revision" AND jsonPayload.msg:"ir command"' \
  --limit 50 --format json
```

見方は、同じ `commandId` と `attempt` で backend の `ir command claimed` と home-relay の `command timing` を並べ、上の式で検出→送信完了を足す。認識イベントが backend に届くまでの時間は `detectToQueueMs` に含まれる。

#### 短縮の方法

backend の claim を長いポーリングにした。`waitSeconds`（最大25秒）を付けると、命令が無い間は 200ms 間隔でキューを見直し、命令が入り次第すぐ返す。home-relay は既定で `CLAIM_WAIT_SECONDS=20` を付け、`POLL_INTERVAL_SECONDS` は 0.2 秒にした。これで命令が来てから取得するまでの待ちは、従来の最大5秒（平均2.5秒）から、最大約0.2秒＋通信時間になった。アイドル時の claim 応答が空で返った直後も 0.2 秒で次を開くため、その間の検出も 0.2 秒以内に取りに行ける。

- at-most-once は変えていない。リース・attempts・`start` の意味、再取得の条件は従来どおりで、長いポーリングは同じ claim を繰り返すだけ。
- 学習も同じ claim を使う。学習中の取得間隔（`LEARNING_POLL_INTERVAL_SECONDS`）は従来どおり。
- ローカル/模擬の確認: claim 保留中に命令を入れると、待ち時間の残りを待たずに返ることを backend のテストで確認（約0.3秒で返却）。命令が無いときは指定秒数で空のまま返る。実機の通しは軍曹の確認待ち。
- 軍曹の実機確認: ジェスチャを5回行い、毎回 `detectToQueueMs + queueWaitMs + claimToStartMs + sendMs` を計算して**平均**を出す。通常時は平均 1000ms 未満が目安で、最大値も記録する。`queueWaitMs` / `claimToStartMs` が大きい場合は home-relay の稼働と `CLAIM_WAIT_SECONDS`、`sendMs` が大きい場合は ESP32 の応答を見る。
- 模擬中継での確認: home-relay のテストで、模擬クラウドの claim 応答から模擬端末の送信完了までが1秒未満であること、端末に100ms・結果報告に350msの遅延を入れても `sendMs` が約100msで `reportMs` が約350msに分かれることを確認している。

#### 連続操作を最新優先にする（#312）

続けてボタンを押すと、以前は押した順に1件ずつ直列で送っていた。古い指示が残ると、送信が終わるまで待たされ、意図と違う動作にもなる。そこで、まだ送っていない `send` は新しい命令で置き換える（最新優先）。

- `send` をキューへ保存するとき、同じ `controllerId` の `PENDING` な `send` をすべて `DONE` にし、`error='superseded by newer command'` を付ける（保存と同時のトランザクション）。キューに残るのは新しい1件だけ。
- 同じコントローラーの**保存と claim は、同じトランザクション内ロック（`pg_advisory_xact_lock`）で直列化**する。ロックを取ってから保存時刻を決めるので、同時に押しても保存順と時刻の順が一致する。claim 側も同じロックを取るため、期限切れの命令を戻す処理と新しい命令の保存が交錯せず、1回の claim が新旧2件を返すことはない。
- 実際に送信を始めた `IN_PROGRESS` の1件は取り消さない。`learn_start` / `learn_status` / `learn_stop` は対象外で、学習の順序は変えない。
- claim するときも、新しい `send` がある未送信の `send` は `DONE` にする。送信中だった命令のリースが切れて未送信のまま戻ってきた場合も、新しい指示に置き換えられたものとして配信しない（理由が残る）。後続の `send` が無いときは従来どおり再配信する。
- `limit` は学習命令のために従来どおり使う。`send` は残る1件だけが返る。
- 置き換えた古い命令は、キューの状態（`DONE` と理由）で分かる。操作ログ（ActionLog）は実行の記録なので書き換えない。古いボタン押下のログは、実際には送っていなくても残る。

変更の前後を比べるときの手順（実クラウド・実機は軍曹の作業）:

1. **条件**: 中継役が claim する前に、同じボタンを素早く3回押す（3件とも最初の claim より前に保存される）。こうすると変更前は3件が `PENDING` で残り、変更後は2件が置き換わる。押す間隔が claim より長いと、置き換えは起きにくい。
2. 変更前のリビジョンで同じ操作をし、6.12 の `ir command claimed` と home-relay の `command timing` を `commandId` で並べ、各命令の `queueWaitMs` と `claimToStartMs` を記録する。変更前は3件とも順に送られるため、2件目・3件目の待ちが大きくなる。
3. 変更後のリビジョンで同じ操作をする。`ir command claimed` は1件だけになり、`queueWaitMs` は保存から claim まで（長いポーリング中なら約0.2秒以内）、`claimToStartMs` は claim 応答から送信開始までになる。
4. **最後の押下から送信開始まで**は、次の式で見積もる。

   `（保存時刻 − 最後の押下時刻）＋ queueWaitMs ＋ claimToStartMs ＋ 通信時間`

   保存時刻はその命令の `createdAt`（UTC）、最後の押下時刻は画面を見て記録した時刻。最新の命令は押した瞬間に保存されるので、ふつう最初の項はほぼ0秒。目標は通常時1秒以内（検出→送信完了の式は6.12 のとおり）。

   ただし**通信時間（backend が claim してから中継役が応答を受け取るまで）は、今のログでは測れない**。home-relay の `command timing` は claim 応答を受けてからの経過（`claimToStartMs`）だけで、受信時刻そのものを出していない。既存ログで比べる値は、通信時間を除いた `（保存時刻 − 最後の押下時刻）＋ queueWaitMs ＋ claimToStartMs` になる（通常会場の回線なら数十msの過小評価）。通信時間まで含めて測るには home-relay に受信時刻（wall clock）を出す変更が別途必要で、この手順では対象外。
5. `queueWaitMs` / `claimToStartMs` が大きいままなら、home-relay の稼働と `CLAIM_WAIT_SECONDS`、`sendMs` が大きいなら ESP32 の応答を見る（実機の送信時間は軍曹の確認。ソフト側の値とは分けて扱う）。
6. 置き換えが効いたかは、**DB の命令レコード**で見る（`superseded` はアプリログには出ない）。Cloud SQL へ接続し、試したコントローラーと測定区間（3回押した前後）に絞って、状態と理由ごとに数える。

   ```sql
   SELECT status, error, count(*)
   FROM ir_commands
   WHERE type = 'send'
     AND controller_id = '<IR の controllerId（既定 main-ir）>'
     AND created_at >= '<測定開始のUTC>' AND created_at < '<測定終了のUTC>'
   GROUP BY status, error;
   ```

   3回押したとき、`DONE` かつ `error` が空が1件、`DONE` かつ `superseded by newer command` が2件なら期待どおり。`status` を条件に入れるのは、`error` が空の `PENDING` や `IN_PROGRESS` を成功と数えないため。`controller_id` で絞らないと、他のコントローラーや別の操作の送信が混ざる。`error` が空の `send` が3件残っている場合は、変更前のリビジョンが動いているか、押した間隔が claim より長い（claim の方が先に動くと置き換えは起きない）。

#### Cloud Run への影響

- backend は展示中 min1/max1 のまま。長いポーリングでもインスタンス数は増えない。
- 待機中の claim は約20秒に1リクエスト（従来は5秒に1回）。保留中は 200ms ごとにキューの確認をする。1回の確認は、期限切れの再投入・送信済みの確定・置き換え・取得の**4本の UPDATE 文を1トランザクション**で実行する（`store/postgres.go` の `ClaimIRCommands`）。空キューでも、中継役1台あたり待機中に概算 **5トランザクション・20本の UPDATE 文/秒**。実際に更新される行数はキュー次第で、Cloud SQL の負荷増加率は**未測定**。
- **CPU 時間**: Cloud Run の既定（リクエスト処理中だけ CPU を割り当て）では、claim を保留している間もリクエスト時間として CPU が課金対象になる。1 vCPU / 512MiB を24時間保留し続けた場合の上限は約 $2.2/日（vCPU 約 $2.07、メモリ約 $0.11、東京のリスト価格の概算）。月間の無料枠（180,000 vCPU 秒・360,000 GiB 秒）で、1 vCPU 連続なら約2.1日分。展示が数日なら無料枠内か、超えても数ドル。**実請求額は未確認**。
- 費用を優先するなら `CLAIM_WAIT_SECONDS=0` にする（待機中はリクエストがすぐ終わる）。その場合の取得間隔は `POLL_INTERVAL_SECONDS` で決まり、既定 0.2 秒なら遅延は小さいが、待機中のリクエスト数（5回/秒）が増える。
- リクエストの実行時間は最大25秒。Cloud Run のタイムアウト（backend は3600秒）内で、home-relay 側も待ち時間の分だけ HTTP タイムアウトを延ばす。

### 6.13 ライブ表示（/live、#311）

会場でカメラ映像に手の骨格・判定モーション・信頼度を重ねる画面。元のカメラ中継 → 認識の経路は変えず、認識が終わった最新フレームを、そのフレームの骨格と組にして、視聴者がいるときだけ `/preview` で再配信する（認識が1枚遅れても骨格が消えない）。映像は保存しない。

**Deploy app が行うこと**（fps・視聴上限は任意の変数で変更できる）:

1. 認識サービスに `PREVIEW_ENABLED` を渡す（公開のときだけ `true`）。Cloud Run の同時リクエストは 6 にする（WebSocket の取り込み 1 本 + 視聴（既定 4 人。`PREVIEW_MAX_VIEWERS` で 1〜5 に変更可）+ 予備（既定 1 人。視聴 5 人にすると無し））。
2. `PREVIEW_MAX_FPS` / `PREVIEW_MAX_VIEWERS` が設定されていれば、認識サービスの env に渡す。未設定なら env から外し、アプリ既定（fps 5・視聴者 4）にする。
3. 認識が公開（`RECOGNITION_ALLOW_UNAUTHENTICATED=true`）のときだけ、配備後に backend へ `PREVIEW_WS_URL=wss://<認識の URL>/preview` を設定する。
4. 認識を無効にしたとき、または非公開に戻したときは、backend から `PREVIEW_WS_URL` を外す（`/live` は「利用できません」、トークン要求は 503）。

**展示中に fps・視聴上限を変える（#339）**:

会場の回線が細いときなどに、`gcloud` を手打ちせず Deploy app のリポジトリ変数（Settings → Secrets and variables → Actions → Variables）で調整できる。未設定なら認識アプリの既定（fps 5・視聴者 4）を使う。

| 変数 | 既定 | 範囲 | 効果 |
|---|---|---|---|
| `PREVIEW_MAX_FPS` | 5 | 1〜10 | `/preview` の配信フレーム数。回線が細いときは 2 などに下げる（`cloud-recognition.md` §10.2）。 |
| `PREVIEW_MAX_VIEWERS` | 4 | 1〜5 | 同時に `/live` を見られる人数。超えた接続は 429。6 以上にできない理由は下の注記を読む。 |

注: `PREVIEW_MAX_VIEWERS` に設定できるのは 1〜5。Cloud Run の同時リクエストは 6・最大インスタンスは 1 のため、同時に処理できるのは取り込み 1 本と視聴 5 人まで（既定の 4 人 + 予備 1）。視聴を 5 人にすると予備が無くなり、6 人以上を同時に受けるには同時リクエスト枠の設計変更が別途必要（6 以上は Deploy app の検証で失敗する）。

1. 変数を変えて Deploy app（workflow_dispatch）を実行する。Deploy app は backend・front・認識（`RECOGNITION_ENABLED=true` のとき）の3サービスを配備するため、どれも新しいリビジョンに切り替わる。fps・視聴上限の変更が反映されるのは認識だけ。
2. `/live` を開き直し、表示の fps と同時視聴で確認する。反映は認識サービスの新しいリビジョンへの切り替え後。
3. 戻すときは変数を空にして Deploy app を実行する。`PREVIEW_MAX_FPS` / `PREVIEW_MAX_VIEWERS` が認識の env から外れ、アプリ既定（5・4）に戻る。
4. `gcloud` で直接 env を変えた場合も、次の Deploy app で上書きされる（未設定なら外れる）。恒久的な値は vars に置く。

範囲外（例: fps 11、視聴者 0 や 6）は Deploy app の「Validate recognition settings」で失敗し、配備しない。

**使うための条件**:

- `RECOGNITION_ENABLED=true` と `RECOGNITION_ALLOW_UNAUTHENTICATED=true`。ブラウザが認識サービスへ直接つなぐため、認識が公開されている必要がある。守りはアプリ層の 60 秒トークン（セッション必須）で行う。
- 鍵は新しい Secret を増やさない。backend が `INTERNAL_API_KEY`、認識が `GO_API_KEY`（同じ値）で HMAC を検証する。
- backend は `ADMIN_PASSWORD` が空だと、`PREVIEW_WS_URL` を設定しても起動しない（セッションなしで視聴トークンを発行しないため）。

**Terraform だけで apply する場合**: backend の Cloud Run URL を先に作る必要があり、backend → recognition の参照は循環する。`infra/terraform.tfvars` の `preview_ws_url` に `wss://<認識の URL>/preview` を入れて apply するか、Deploy app を1回実行して設定する（tfvars が空のまま Terraform を apply すると、Deploy app が入れた値は消える）。

**Terraform apply でプレビューの変数が外れる**: `infra/cloud_run.tf` の認識サービスの `env` 定義（330行以降）には `PREVIEW_MAX_FPS` / `PREVIEW_MAX_VIEWERS` がない。Deploy app は `gcloud run deploy --update-env-vars` でこの2つを認識の env に入れるため、後から Terraform で認識サービスを apply すると、定義に無い env として外れ、アプリ既定（fps 5・視聴者 4）に戻る見込み。実際の apply では未確認。展示の前に Terraform を apply した場合は、Deploy app をもう一度実行して変数を入れ直す。Terraform 側で値を管理するには変数と env の追加が必要で、現在は未対応（必要なら別 issue）。

**確認方法**:

1. 画面にログインし、左のメニューから **Live** を開く。
2. 状態が「ライブ」になり、映像・骨格・判定名・信頼度・fps・最終更新が出ることを確認する。カメラ中継を止めると「映像待ち」になる。
3. モーションを判定させたあと、判定名・信頼度が約3秒（`PREVIEW_MAX_MOTION_AGE_SECONDS`、既定 3 秒）で消え、映像と骨格は続くことを確認する。消えない、またはすぐ消える場合は認識の `PREVIEW_MAX_MOTION_AGE_SECONDS` を確認する（0 以下は起動エラー）。この体感は実機・実クラウドで未確認。
4. ログインせずに `POST /api/preview/token` を叩くと 401。`PREVIEW_WS_URL` が空なら 503。
5. 帯域の実測は [cloud-recognition.md §10.3](./cloud-recognition.md#103-実測手順) の手順で行う。

**うまくいかないとき**:

| 症状 | 確認すること |
|---|---|
| `/live` が「利用できません」 | backend の `PREVIEW_WS_URL` が設定されているか（`gcloud run services describe <backend> --format='value(spec.template.spec.containers[0].env)'`）。`RECOGNITION_ENABLED=true` と `RECOGNITION_ALLOW_UNAUTHENTICATED=true` で Deploy app を実行したか |
| 「接続中」のまま、または 401 | 認識の URL が `wss://` か、ブラウザから認識サービスへ到達できるか（`RECOGNITION_ALLOW_UNAUTHENTICATED=true`）。PC の時計が大きくずれていないか |
| 映像は出るが骨格が出ない | カメラに手が写っているか。`/live` の判定表示は、しきい値を超えて実際に送信した判定だけを出す |
| 映像待ちが続く | 家のカメラ中継が認識へ接続しているか（設計 §3.3 の切り分け） |

## 7. 費用の注意

- **Cloud SQL**: インスタンスは稼働時間で課金される。停止（`NEVER`）でインスタンス課金は止まるが、**ストレージとバックアップは残る**。夜間の自動処理は 23:00 JST の停止だけで、**朝の自動起動は無い**。次の起動は軍曹の手動 start（Start / Stop app）または Deploy app に依存する。停止時間は運用次第で、「半分になる」とは限らない。
- **Cloud Run**: 最小インスタンス 0 なので待機中の課金はない。リクエスト数と実行時間で課金。
- **操作ログの保持期間（`ACTION_LOG_RETENTION_DAYS`）**: 既定は `0` で、操作ログ（`action_logs`）は**自動では削除されない**。長く運用すると行が増え、Cloud SQL のストレージとバックアップを占める（停止中もストレージ課金は残る）。Deploy app はこの値をまだ渡していないため、設定するときは Cloud Run の backend に env を直接足す:

  ```bash
  # 例: 90日より古い操作ログを毎日削除する
  gcloud run services update remo-trace-backend --region asia-northeast1 \
    --update-env-vars ACTION_LOG_RETENTION_DAYS=90
  ```

  `1` 以上にすると、起動時に1回と、その後 24 時間ごとに、指定日数より古い操作ログを 1000 件ずつ削除する。負の値は起動エラー。`--update-env-vars` は他の env を消さず、Deploy app を再実行しても残る（Deploy app も同じ `--update-env-vars` を使う）。やめるときは `ACTION_LOG_RETENTION_DAYS=0` にするか `--remove-env-vars ACTION_LOG_RETENTION_DAYS` で外す。動いたかは backend のログ `action log retention applied`（`deleted` / `retention_days` / `cutoff`）で確認する。設定後の初回の削除で、期限を過ぎた既存の操作ログが消える点に注意する。
- **Cloud Run（認識）**: WebSocket が開いている間はインスタンス課金（CPU・メモリ）。2 vCPU / 4 GiB で約 $0.16/時、無料枠（240,000 vCPU 秒・450,000 GiB 秒/月）を超えた分だけ。詳細は `docs/cloud-recognition.md` §4。
- **パブリック IPv4 は付けない**（待機中の IPv4 課金を避ける）。
- **Artifact Registry**: 0.5 GiB まで無料。直近 5 世代を保持し、30 日を超えた古い世代は削除する。
- **予算通知**: 月額（既定 20）と 50% / 90% / 100% で通知。通貨は請求アカウントの通貨に合わせる（USD 以外なら `budget_currency_code` を変える）。
- 概算は `docs/cloud-architecture.md` §8。東京リージョンの実単価・egress は未確認。

## 8. 戻し方

### 8.1 直前のリビジョンへ戻す

```bash
gcloud run revisions list --service remo-trace-front --region asia-northeast1
gcloud run services update-traffic remo-trace-front --region asia-northeast1 \
  --to-revisions REVISION_NAME=100
```

backend も同様。

**Deploy app はチェックアウトしたソースから常にビルドするため、古い `image_tag` を指定しても過去のイメージには戻らない**（同じタグ名で新しい内容を push する）。旧版へ戻す場合は、上のリビジョンの traffic 切り替えを使う。

**#308 より前の backend へ戻すときの順序**: 旧 backend は claim の `waitSeconds` を知らず HTTP 400 を返すため、新しい home-relay（既定 `CLAIM_WAIT_SECONDS=20`）のままだと取得できない。先に home-relay を `CLAIM_WAIT_SECONDS=0` で再起動する（または止める）→ backend の traffic を旧リビジョンへ戻す、の順で行う。戻した後も home-relay を新しい版に上げ直す場合は `CLAIM_WAIT_SECONDS=0` のままでよい。

### 8.2 止める

- 一時停止: **Start / Stop app** の `stop`（DB のデータは残る）。
- 完全に消す: Cloud SQL / Cloud Run の削除は破壊的で、`deletion_protection` が有効。必要な場合だけ軍曹が手動で行う（この文書では手順にしない）。

## 9. よくある失敗

| 症状 | 確認点 |
|---|---|
| deploy が WIF で失敗（`unauthorized_client` など） | `WIF_PROVIDER` が配備用（`terraform output workload_identity_provider`）か。`DEPLOY_SERVICE_ACCOUNT` が `github-deploy` か。リポジトリ・main・`production` の条件に合っているか |
| stop が WIF で失敗 | `STOP_WIF_PROVIDER` / `STOP_SERVICE_ACCOUNT`（`github-stop`）を使っているか。`production` または `production-nightly` か |
| 403（権限不足） | deploy 用 SA の `run.admin`・`artifactregistry.writer`・custom role、実行用 SA の `cloudsql.client` / `secretmanager.secretAccessor` を確認 |
| stop の Cloud Run 更新だけ 403（`iam.serviceaccounts.actAs`） | stop 用 SA に、実行用 SA に限定した `roles/iam.serviceAccountUser` が無い（#294）。§3.5 の「停止用 SA の actAs 権限だけを追加する」を実行する。急ぐ場合は `infra/README.md` の「権限」にある手動コマンドを使う |
| Secret が見つからない | `terraform output secret_ids` の名前と Cloud Run の参照（`database-url` など）が一致するか。`latest` の版があるか |
| Cloud Run が起動しない（PORT） | Cloud Run が `PORT` を注入する。コンテナは 8080 で待ち受ける（`PORT` を環境変数で設定しない）。front は `HOST=0.0.0.0` |
| DB に接続できない | 停止中（`activationPolicy=NEVER`）でないか。プライベート IP・Direct VPC egress。`sslmode=require` と Cloud SQL の `ENCRYPTED_ONLY`。deploy は停止中なら自動で起動する |
| 画面は出るが API で CORS エラー | backend の `ALLOWED_ORIGINS` が front の URL と一致するか（`localhost` と `127.0.0.1` は別）。deploy が最後に更新する |
| マイグレーションが詰まる | 複数インスタンスでも `schema_migrations` を排他ロックして直列化する。起動ログを確認 |
| クラウド認識に接続できない | §6.9（鍵・公開設定・URL・0 台からの起動待ち）を確認 |
| 認識は動くが画面に検出が出ない | 認識 → backend の `GO_API_KEY`（`internal-api-key`）と `CAMERA_ID`、モーションの紐付けを確認 |
| クラウド認識の検出が「失敗」で Error Message が `camera is not registered or enabled` | まず対象イベントの Error Message・Camera を確認する。`GET /api/cameras` が 200 で対象 ID が無ければ未登録、`isEnabled: false` なら運用上有効にする場合だけ UPDATE する。既定 `cloud-camera` が無いときの通常手順は backend の配備と migration 010 の適用確認。行が有効なのに拒否される場合は、認識の `CAMERA_ID` / `GO_API_URL` と照合する（§6.3） |

## 10. 確認状況

### 10.1 確認済み（2026-12-03）

軍曹が Cloud Shell で実行し、アルが結果を確認した範囲（原出力はこのリポジトリに無い）。

- **`terraform apply`**: 実行済み（初回セットアップ。アルの報告）。
- **Deploy app**: 2026-12-03 に `main` から deploy し、front / backend が成功。認識サービスはスキップ（run 47051858409）。
- **§5.5 スモークテスト**: 停止・再開（`--stop-start`）を除く通常の項目は OK。
  - 確認した項目: front / backend の `/api/healthz`、front 経由の `/api/auth/me` とログイン、未ログインの管理 API 401、`X-API-Key` 付き試験検出イベントの受理、操作ログへの記録。
  - この実行は front の proxy（localhost）経由で、backend の一般公開到達性や `X-Relay-Token` は検証していない。
- 上記の成功から確認できた:
  - WIF の `production` environment を使った認証（deploy の成功）。
  - Cloud Run（Direct VPC egress）から Cloud SQL への接続（`sslmode=require` の `DATABASE_URL` で `/api/healthz` が 200）。
  - 実際に使った秘密の配線: `database-url`（healthz）、`admin-password` / `admin-session-secret`（ログイン）、`internal-api-key`（検出イベント）。`relay-token` や Tuya はこのスモークでは未検証。

### 10.2 未確認

- **stop / start** の実行（deploy は確認済み。停止・再開は未実行）。
- **backend の一般公開到達性**（スモークは proxy 経由）と **`X-Relay-Token`（中継 API）**、Tuya の実動作。
- 予算通知の到達、東京リージョンの実費用。
- 認識のクラウド化（§6）の実配備・WebSocket 接続・家のカメラ中継との通し・処理速度。実クラウドでは未実行。
