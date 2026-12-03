output "artifact_repository" {
  value       = google_artifact_registry_repository.images.registry_uri
  description = "イメージを push するリポジトリ（例: asia-northeast1-docker.pkg.dev/PROJECT/remo-trace）。"
}

output "front_url" {
  value       = google_cloud_run_v2_service.front.uri
  description = "front の URL。backend の ALLOWED_ORIGINS に入れる。"
}

output "backend_url" {
  value       = google_cloud_run_v2_service.backend.uri
  description = "backend の URL。"
}

output "recognition_url" {
  value       = var.recognition_enabled ? google_cloud_run_v2_service.recognition[0].uri : ""
  description = "認識サービスの URL。家のカメラ中継の送信先（wss://.../ws/frames）。無効時は空。"
}

output "cloud_sql_connection_name" {
  value       = google_sql_database_instance.main.connection_name
  description = "Cloud SQL の接続名（PROJECT:REGION:INSTANCE）。"
}

output "cloud_sql_private_ip" {
  value       = google_sql_database_instance.main.private_ip_address
  description = "Cloud SQL のプライベート IP。DATABASE_URL のホストに使う。"
}

output "secret_ids" {
  value       = { for name, secret in google_secret_manager_secret.this : name => secret.secret_id }
  description = "Secret Manager の秘密の名前（値は含まない）。"
}

output "deploy_service_account_email" {
  value       = google_service_account.deployer.email
  description = "GitHub Actions が impersonate するサービスアカウント。"
}

output "workload_identity_provider" {
  value       = google_iam_workload_identity_pool_provider.deploy.name
  description = "deploy workflow の workload_identity_provider。"
}

output "stop_service_account_email" {
  value       = google_service_account.stopper.email
  description = "stop workflow が impersonate するサービスアカウント。"
}

output "stop_workload_identity_provider" {
  value       = google_iam_workload_identity_pool_provider.stop.name
  description = "stop workflow の workload_identity_provider。"
}

output "recognition_ingest_keys_secret" {
  value       = "recognition-ingest-keys"
  description = "HMAC トークンの kid 一覧（JSON）を入れる Secret Manager の名前。値は含まない。"
}
