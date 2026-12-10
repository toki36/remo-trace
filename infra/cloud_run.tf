locals {
  front_image       = var.front_image != "" ? var.front_image : "${google_artifact_registry_repository.images.registry_uri}/front:${var.image_tag}"
  backend_image     = var.backend_image != "" ? var.backend_image : "${google_artifact_registry_repository.images.registry_uri}/backend:${var.image_tag}"
  recognition_image = var.recognition_image != "" ? var.recognition_image : "${google_artifact_registry_repository.images.registry_uri}/recognition:${var.image_tag}"

  # 環境変数名 -> Secret Manager の名前（#141・#146）。deploy workflow と同じ対応。
  backend_secret_env = merge(
    {
      ADMIN_PASSWORD   = "admin-password"
      SESSION_SECRET   = "admin-session-secret"
      INTERNAL_API_KEY = "internal-api-key"
      RELAY_TOKEN      = "relay-token"
    },
    # Tuya の値は実機で使うときだけ参照する。dry-run では Secret の版が
    # 無くても起動できるよう、参照自体を作らない（#160）。
    var.tuya_dry_run ? {} : {
      TUYA_ACCESS_ID  = "tuya-access-id"
      TUYA_SECRET_KEY = "tuya-secret-key"
    },
  )

  # 実機の Tuya プラグ device ID（#292）。空の項目は env を渡さない。
  # 秘密ではないが、実値は tfvars にだけ書く。
  plug_device_env = {
    for name, id in {
      PLUG_A_ID = trimspace(var.plug_a_id)
      PLUG_B_ID = trimspace(var.plug_b_id)
      PLUG_C_ID = trimspace(var.plug_c_id)
    } : name => id if id != ""
  }
}

# Cloud Run の実行用サービスアカウント。DB と Secret Manager への読み取りだけを持つ。
resource "google_service_account" "runtime" {
  account_id   = var.runtime_service_account_id
  display_name = "remo-trace Cloud Run runtime"
}

resource "google_project_iam_member" "runtime_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_project_iam_member" "runtime_sql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_project_iam_member" "runtime_secrets" {
  project = var.project_id
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

# backend（Go API）。PORT と DATABASE_URL は環境変数、DB は Cloud SQL 接続。
resource "google_cloud_run_v2_service" "backend" {
  name                = var.backend_service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection

  template {
    service_account = google_service_account.runtime.email
    # SSE（/api/logs/stream）を切らないよう、リクエストの上限を広げる。
    timeout = "3600s"

    scaling {
      # ログの SSE は backend のプロセス内 LogHub で配信するため、複数
      # インスタンスだと POST と SSE が別インスタンスに当たり届かない。
      # 展示中は tfvars で min=1 / max=1 にする（コールドスタートも避ける）。
      min_instance_count = var.backend_min_instances
      max_instance_count = var.backend_max_instances
    }

    # Cloud SQL のプライベート IP（10.x）へは Direct VPC egress で届く。
    vpc_access {
      network_interfaces {
        network    = google_compute_network.db.id
        subnetwork = google_compute_subnetwork.db.id
      }
      egress = "PRIVATE_RANGES_ONLY"
    }

    containers {
      image = local.backend_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.this["database-url"].secret_id
            version = "latest"
          }
        }
      }

      env {
        name  = "ALLOWED_ORIGINS"
        value = var.allowed_origins
      }

      env {
        name  = "TUYA_REGION"
        value = var.tuya_region
      }

      env {
        name  = "TUYA_DRY_RUN"
        value = var.tuya_dry_run ? "true" : "false"
      }

      env {
        name  = "IR_RELAY_MODE"
        value = var.ir_relay_mode ? "true" : "false"
      }

      # 実機の Tuya プラグ device ID（#292）。未設定の項目は env を作らない。
      dynamic "env" {
        for_each = local.plug_device_env
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name  = "AUTH_REQUIRED"
        value = var.auth_required ? "true" : "false"
      }

      # 認証用の秘密（#141）。対応は local.backend_secret_env と infra/README.md。
      dynamic "env" {
        for_each = local.backend_secret_env
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.this[env.value].secret_id
              version = "latest"
            }
          }
        }
      }

      # ライブプレビュー（#311）。ブラウザは認識サービスの /preview へ直接つなぐ。
      # recognition の URL は backend より後に決まるため、ここでは tfvars の値だけを
      # 渡す。deploy workflow は認識の配備後に同じ env を更新する。
      # 認識サービス自体が無効（recognition_enabled=false）なら URL も渡さない。
      dynamic "env" {
        for_each = (
          var.recognition_enabled
          && var.recognition_allow_unauthenticated
          && trimspace(var.preview_ws_url) != ""
          ? [trimspace(var.preview_ws_url)]
          : []
        )
        content {
          name  = "PREVIEW_WS_URL"
          value = env.value
        }
      }

      startup_probe {
        initial_delay_seconds = 3
        period_seconds        = 5
        failure_threshold     = 12
        timeout_seconds       = 3

        http_get {
          path = "/healthz"
          port = 8080
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.backend_min_instances <= var.backend_max_instances
      error_message = "backend_min_instances は backend_max_instances 以下にしてください。"
    }
  }

  depends_on = [
    google_sql_database_instance.main,
    google_secret_manager_secret.this,
    google_project_iam_member.runtime_sql_client,
    google_project_iam_member.runtime_secrets,
  ]
}

# front（React Router の SSR）。backend の URL は実行時の環境変数で渡す（#126）。
resource "google_cloud_run_v2_service" "front" {
  name                = var.front_service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection

  template {
    service_account = google_service_account.runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image = local.front_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      env {
        name  = "HOST"
        value = "0.0.0.0"
      }

      env {
        name  = "BACKEND_PUBLIC_URL"
        value = google_cloud_run_v2_service.backend.uri
      }

      # front→backend の中継で、実クライアント IP が front 由来であることを示す
      # 共有鍵。新しい秘密は増やさず、backend と同じ internal-api-key を使う。
      env {
        name = "INTERNAL_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.this["internal-api-key"].secret_id
            version = "latest"
          }
        }
      }

      startup_probe {
        initial_delay_seconds = 3
        period_seconds        = 5
        failure_threshold     = 12
        timeout_seconds       = 3

        http_get {
          path = "/healthz"
          port = 8080
        }
      }
    }
  }

  depends_on = [
    google_cloud_run_v2_service.backend,
    google_project_iam_member.runtime_secrets,
  ]
}

# 認識（#188 の設計）。WebSocket で家のカメラ中継から JPEG を受け取り、
# 検出だけを backend の /internal/detections へ送る。映像は保存しない。
resource "google_cloud_run_v2_service" "recognition" {
  count = var.recognition_enabled ? 1 : 0

  name                = var.recognition_service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection

  template {
    service_account = google_service_account.runtime.email
    # WebSocket は HTTP リクエストとして扱われる。Cloud Run の上限は 60 分。
    timeout = "${var.recognition_timeout_seconds}s"

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    # WebSocket は接続中もリクエスト枠を 1 つ占有する。カメラ中継の
    # /ws/frames（1 本）とライブプレビューの /preview（最大 4 人）が同じ
    # インスタンスで動けるよう 6 にする（#311）。取り込みの 1 本制限は
    # アプリ側で維持し、2 本目は 429 にする（#189）。
    max_instance_request_concurrency = 6

    # HMAC トークンの kid 一覧（JSON）。秘密はファイルとしてマウントし、
    # アプリが起動中に読み直せるようにする（security §2.1）。
    volumes {
      name = "recognition-ingest-keys"
      secret {
        secret = google_secret_manager_secret.this["recognition-ingest-keys"].secret_id
        items {
          version = "latest"
          path    = "keys.json"
        }
      }
    }

    containers {
      image = local.recognition_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = var.recognition_cpu
          memory = var.recognition_memory
        }
      }

      # 家のカメラ中継から WebSocket で受ける。
      env {
        name  = "INPUT_MODE"
        value = "websocket"
      }

      env {
        name  = "WS_HOST"
        value = "0.0.0.0"
      }

      # Cloud Run が注入する PORT と同じ 8080 で待ち受ける（#189）。
      env {
        name  = "WS_PORT"
        value = "8080"
      }

      env {
        name  = "CAMERA_ID"
        value = var.recognition_camera_id
      }

      env {
        name  = "GO_API_URL"
        value = "${google_cloud_run_v2_service.backend.uri}/internal/detections"
      }

      # 検出イベントの鍵（backend と同じ INTERNAL_API_KEY）。
      env {
        name = "GO_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.this["internal-api-key"].secret_id
            version = "latest"
          }
        }
      }

      # HMAC トークンの kid 一覧ファイル。中身は Secret Manager の
      # recognition-ingest-keys（{kid: secret} の JSON、改行なし）。
      env {
        name  = "RECOGNITION_INGEST_KEYS_FILE"
        value = "/etc/recognition-keys/keys.json"
      }

      volume_mounts {
        name       = "recognition-ingest-keys"
        mount_path = "/etc/recognition-keys"
      }

      # ライブプレビュー（#311）。視聴者がいるときだけ /preview で最新フレームを
      # 再配信する。鍵は backend と同じ internal-api-key（GO_API_KEY）で検証する。
      env {
        name  = "PREVIEW_ENABLED"
        value = var.recognition_allow_unauthenticated ? "true" : "false"
      }

      env {
        name  = "RECOGNITION_ALLOW_LEGACY_KEY"
        value = var.recognition_allow_legacy_key ? "true" : "false"
      }

      # 旧方式（静的 X-API-Key）。移行期間（allow_legacy_key=true）だけ参照する。
      dynamic "env" {
        for_each = var.recognition_allow_legacy_key ? [1] : []
        content {
          name = "WS_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.this["recognition-ingest-secret"].secret_id
              version = "latest"
            }
          }
        }
      }

      startup_probe {
        initial_delay_seconds = 10
        period_seconds        = 5
        failure_threshold     = 24
        timeout_seconds       = 3

        http_get {
          path = "/healthz"
          port = 8080
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition = !(
        var.recognition_allow_legacy_key &&
        var.recognition_allow_unauthenticated
      )
      error_message = "recognition_allow_legacy_key=true と recognition_allow_unauthenticated=true は同時に設定できません（旧 X-API-Key を公開サービスで使わない。設計 §2.1）。"
    }
  }

  depends_on = [
    google_cloud_run_v2_service.backend,
    google_project_iam_member.runtime_secrets,
  ]
}

# ブラウザから直接呼べるようにする（認証はアプリ側の #123 で追加する）。
resource "google_cloud_run_v2_service_iam_member" "front_public" {
  count = var.front_allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = google_cloud_run_v2_service.front.location
  name     = google_cloud_run_v2_service.front.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# 家のカメラ中継はサービスアカウント鍵を持たないため、公開する場合は
# WS_API_KEY（recognition-ingest-secret）で守る。
resource "google_cloud_run_v2_service_iam_member" "recognition_public" {
  count = var.recognition_enabled && var.recognition_allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = google_cloud_run_v2_service.recognition[0].location
  name     = google_cloud_run_v2_service.recognition[0].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_service_iam_member" "backend_public" {
  count = var.backend_allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = google_cloud_run_v2_service.backend.location
  name     = google_cloud_run_v2_service.backend.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
