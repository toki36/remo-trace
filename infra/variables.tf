variable "project_id" {
  type        = string
  description = "GCP のプロジェクト ID。軍曹が用意する。"
}

variable "billing_account" {
  type        = string
  description = "予算通知に使う請求アカウント ID（例: 012345-6789AB-CDEF01）。"
}

variable "region" {
  type        = string
  default     = "asia-northeast1"
  description = "Cloud Run・Cloud SQL・Artifact Registry を置くリージョン。"
}

variable "artifact_repository_id" {
  type        = string
  default     = "remo-trace"
  description = "Artifact Registry の Docker リポジトリ ID。"
}

variable "image_tag" {
  type        = string
  default     = "latest"
  description = "deploy workflow が push するイメージタグ（コミット SHA を想定）。"
}

variable "front_image" {
  type        = string
  default     = ""
  description = "front のイメージ。空なら Artifact Registry の front:<image_tag> を使う。"
}

variable "backend_image" {
  type        = string
  default     = ""
  description = "backend のイメージ。空なら Artifact Registry の backend:<image_tag> を使う。"
}

variable "backend_min_instances" {
  type        = number
  default     = 0
  description = "backend の最小インスタンス数。展示中は 1 にしてコールドスタートを避ける。"
  validation {
    condition     = var.backend_min_instances >= 0 && floor(var.backend_min_instances) == var.backend_min_instances
    error_message = "backend_min_instances must be an integer of 0 or greater."
  }
}

variable "backend_max_instances" {
  type        = number
  default     = 3
  description = "backend の最大インスタンス数。展示中は 1（プロセス内 LogHub でログを配信するため）。"
  validation {
    condition     = var.backend_max_instances >= 1 && floor(var.backend_max_instances) == var.backend_max_instances
    error_message = "backend_max_instances must be an integer of 1 or greater."
  }
}

variable "ir_relay_mode" {
  type        = bool
  default     = true
  description = "ESP32 IR の命令を home-relay のキューへ保存する（クラウドは true）。false はローカルで IR_CONTROLLER_URL を直接使う場合だけ。"
}

variable "recognition_image" {
  type        = string
  default     = ""
  description = "認識サービスのイメージ。空なら Artifact Registry の recognition:<image_tag> を使う。"
}

variable "recognition_enabled" {
  type        = bool
  default     = false
  description = "認識サービスを作るか。秘密の版とイメージが揃い、#196（入力）・#200（GL）が入ってから true にする。"
}

variable "recognition_service_name" {
  type        = string
  default     = "remo-trace-recognition"
  description = "Cloud Run の認識サービスの名前。"
}

variable "recognition_cpu" {
  type        = string
  default     = "2"
  description = "認識サービスの CPU（Cloud Run の limits.cpu。例: \"2\"・\"4\"）。"
}

variable "recognition_memory" {
  type        = string
  default     = "4Gi"
  description = "認識サービスのメモリ（Cloud Run の limits.memory。例: \"4Gi\"）。"
}

variable "recognition_timeout_seconds" {
  type        = number
  default     = 3600
  description = "WebSocket を維持するリクエストタイムアウト（秒）。Cloud Run の上限は 3600。"
  validation {
    condition     = var.recognition_timeout_seconds >= 1 && var.recognition_timeout_seconds <= 3600
    error_message = "recognition_timeout_seconds must be between 1 and 3600."
  }
}

variable "recognition_camera_id" {
  type        = string
  default     = "cloud-camera"
  description = "クラウド認識が検出イベントに付ける camera_id。"
}

variable "preview_ws_url" {
  type        = string
  default     = ""
  description = "ライブプレビュー（#311）の認識サービス URL（wss://.../preview）。空なら無効。deploy workflow が設定する場合は空のままでよい（Terraform で apply すると空に戻る点に注意）。"
}

variable "front_service_name" {
  type        = string
  default     = "remo-trace-front"
  description = "Cloud Run の front サービス名。"
}

variable "backend_service_name" {
  type        = string
  default     = "remo-trace-backend"
  description = "Cloud Run の backend サービス名。"
}

variable "front_allow_unauthenticated" {
  type        = bool
  default     = false
  description = "front を未認証（allUsers）で呼べるようにするか。ブラウザから開くときだけ true。"
}

variable "backend_allow_unauthenticated" {
  type        = bool
  default     = false
  description = "backend を未認証（allUsers）で呼べるようにするか。家の recognition・中継役は IAM トークンを持たないため、true にする場合もアプリ認証（セッション・X-API-Key・X-Relay-Token）を必須にする。"
}

variable "recognition_allow_unauthenticated" {
  type        = bool
  default     = false
  description = "認識サービスを未認証（allUsers）で呼べるようにするか。家のカメラ中継はサービスアカウント鍵を持たないため、公開する場合も WS_API_KEY（recognition-ingest-secret）を必須にする。"
}

variable "recognition_allow_legacy_key" {
  type        = bool
  default     = false
  description = "移行期間だけ旧 X-API-Key（WS_API_KEY）を受け付けるか。切替後は false にして旧鍵の参照も外す。"
}

variable "allowed_origins" {
  type        = string
  default     = ""
  description = "backend の CORS 許可オリジン（カンマ区切り）。apply 後に front の URL を入れる。"
}

variable "tuya_region" {
  type        = string
  description = "Tuya のデータセンター（jp/us/eu/cn/in）。実機で使う場合に合わせる。"
  default     = "us"

  validation {
    condition     = contains(["jp", "us", "eu", "cn", "in"], var.tuya_region)
    error_message = "tuya_region must be one of jp, us, eu, cn, in."
  }
}

variable "tuya_dry_run" {
  type        = bool
  default     = true
  description = "Tuya を実機で使わない間は true。"
}

# 実機の Tuya プラグ device ID（#292）。秘密ではないが、実値は tfvars にだけ書き、
# リポジトリには書かない。空の項目は backend の環境変数として渡さない。
variable "plug_a_id" {
  type        = string
  default     = ""
  description = "実機の Tuya プラグAの device ID。空なら PLUG_A_ID を渡さない。"
}

variable "plug_b_id" {
  type        = string
  default     = ""
  description = "実機の Tuya プラグBの device ID。空なら PLUG_B_ID を渡さない。"
}

variable "plug_c_id" {
  type        = string
  default     = ""
  description = "実機の Tuya プラグCの device ID。空なら PLUG_C_ID を渡さない。"
}

variable "database_tier" {
  type        = string
  default     = "db-f1-micro"
  description = "Cloud SQL のマシンタイプ（デモ用の最小）。"
}

variable "database_disk_size_gb" {
  type        = number
  default     = 10
  description = "Cloud SQL の SSD 容量（GB）。"
}

variable "database_name" {
  type        = string
  default     = "remo_trace"
  description = "アプリが使うデータベース名。DB ユーザーは軍曹が手で作る。"
}

variable "database_instance_name" {
  type        = string
  default     = "remo-trace-db"
  description = "Cloud SQL インスタンス名（プロジェクト内で一意）。"
}

variable "deletion_protection" {
  type        = bool
  default     = true
  description = "Cloud SQL / Cloud Run の削除保護。停止は DB の停止で行い、削除はしない想定。"
}

# Secret Manager の名前と環境変数の対応（#141・#146）。値は入れない。
#   admin-password        -> ADMIN_PASSWORD        (backend)
#   admin-session-secret  -> SESSION_SECRET        (backend)
#   internal-api-key      -> INTERNAL_API_KEY      (backend, recognition と共有)
#   relay-token           -> RELAY_TOKEN           (backend, home-relay と共有)
#   database-url          -> DATABASE_URL          (backend)
#   tuya-access-id        -> TUYA_ACCESS_ID        (backend, 実機のみ)
#   tuya-secret-key       -> TUYA_SECRET_KEY       (backend, 実機のみ)
#   recognition-ingest-secret -> WS_API_KEY        (recognition, 旧方式。移行中だけ)
#   recognition-ingest-keys   -> ファイル /etc/recognition-keys/keys.json (recognition, HMAC の kid 一覧)
variable "secret_names" {
  type        = list(string)
  description = "Secret Manager に用意する秘密の名前だけ（値は入れない）。"
  default = [
    "database-url",
    "admin-password",
    "internal-api-key",
    "relay-token",
    "admin-session-secret",
    "recognition-ingest-secret",
    "recognition-ingest-keys",
    "tuya-access-id",
    "tuya-secret-key",
  ]
}

variable "auth_required" {
  type        = bool
  default     = true
  description = "backend に AUTH_REQUIRED=true を渡し、秘密が無ければ起動を拒否させる。"
}

variable "budget_amount_usd" {
  type        = number
  default     = 20
  description = "月額予算の金額。通貨は budget_currency_code。"
}

variable "budget_currency_code" {
  type        = string
  default     = "USD"
  description = "予算の通貨。請求アカウントの通貨（JPY など）に合わせる。"
}

variable "budget_threshold_percents" {
  type        = list(number)
  default     = [0.5, 0.9, 1.0]
  description = "予算の通知しきい値（割合）。0.5 なら 50%。"
}

variable "github_repository" {
  type        = string
  default     = "toki36/remo-trace"
  description = "WIF で許可する GitHub リポジトリ（owner/name）。"
}

variable "github_deploy_service_account_id" {
  type        = string
  default     = "github-deploy"
  description = "GitHub Actions が impersonate するサービスアカウントの ID。"
}

variable "runtime_service_account_id" {
  type        = string
  default     = "remo-trace-runtime"
  description = "Cloud Run が使う実行用サービスアカウントの ID。"
}

variable "workload_identity_pool_id" {
  type        = string
  default     = "github"
  description = "Workload Identity Pool の ID。"
}

variable "stop_service_account_id" {
  type        = string
  default     = "github-stop"
  description = "夜間・手動停止用サービスアカウントの ID。"
}

variable "stop_workload_identity_pool_id" {
  type        = string
  default     = "github-stop"
  description = "停止 workflow 用 Workload Identity Pool の ID（配備用とは別プール）。"
}

variable "stop_workload_identity_provider_id" {
  type        = string
  default     = "github-oidc-stop"
  description = "停止 workflow 用 Workload Identity Provider の ID。"
}

variable "nightly_stop_role_id" {
  type        = string
  default     = "remoTraceNightlyStop"
  description = "Cloud SQL 起動・停止と Cloud Run 最小インスタンス変更だけの custom role ID。"
}

variable "workload_identity_provider_id" {
  type        = string
  default     = "github-oidc"
  description = "Workload Identity Provider の ID。"
}
