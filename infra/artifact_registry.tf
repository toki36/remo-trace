# コンテナイメージの置き場。front / backend を同じリポジトリへ push する。
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = var.artifact_repository_id
  format        = "DOCKER"
  description   = "remo-trace の front / backend イメージ"

  # 直近 5 世代だけ残し、それより古いものは 30 日後に削除する。
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"

    most_recent_versions {
      keep_count = 5
    }
  }

  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"

    condition {
      older_than = "30d"
    }
  }
}
