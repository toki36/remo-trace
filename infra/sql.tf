# Cloud SQL（PostgreSQL 16）。最小構成（単一ゾーン、共有 CPU、SSD 10GB）。
# DB ユーザーとパスワードは軍曹が手で作り、Secret Manager の database-url に入れる。
resource "google_sql_database_instance" "main" {
  name                = var.database_instance_name
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.deletion_protection

  depends_on = [google_service_networking_connection.private_services]

  # 起動・停止は Start / Stop app（gcloud）が行う。Deploy app も停止中の DB を起動する。
  # Terraform は既存インスタンスの更新時に activation_policy を変更しない
  # （ignore_changes。新規作成時は Cloud SQL の既定 ALWAYS に従う）。#278
  lifecycle {
    ignore_changes = [settings[0].activation_policy]
  }

  settings {
    # 新規インスタンスの既定は ENTERPRISE_PLUS で、db-f1-micro は使えない。
    # 設計・費用（docs/cloud-architecture.md §4.2/§8）に合わせて ENTERPRISE を明示する。
    edition           = "ENTERPRISE"
    tier              = var.database_tier
    disk_size         = var.database_disk_size_gb
    disk_type         = "PD_SSD"
    availability_type = "ZONAL"

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.db.id
      # 暗号化されていない接続を拒否する（設計 §4.2 の sslmode=require に対応）。
      ssl_mode = "ENCRYPTED_ONLY"
    }

    # 03:00 JST（18:00 UTC）に自動バックアップ。
    backup_configuration {
      enabled    = true
      start_time = "18:00"
    }
  }
}

resource "google_sql_database" "app" {
  name     = var.database_name
  instance = google_sql_database_instance.main.name
}
