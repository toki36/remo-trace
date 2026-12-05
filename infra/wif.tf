# GitHub Actions からの鍵なし認証（Workload Identity Federation）。
# 手動配備（deploy-app.yml）と停止（deploy-stop.yml）で認証主体と権限を分ける。
# 鍵ファイルは作らない。
# 配備と停止でプール自体を分ける（同じプールだと principalSet が同じになり、
# 停止用 SA を配備 workflow から impersonate できてしまう）。
resource "google_iam_workload_identity_pool" "deploy" {
  workload_identity_pool_id = var.workload_identity_pool_id
  display_name              = "GitHub Actions (deploy)"
}

resource "google_iam_workload_identity_pool" "stop" {
  workload_identity_pool_id = var.stop_workload_identity_pool_id
  display_name              = "GitHub Actions (stop)"
}

# 手動配備用。deploy-app.yml の workflow だけがトークンを交換できる。
resource "google_iam_workload_identity_pool_provider" "deploy" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.deploy.workload_identity_pool_id
  workload_identity_pool_provider_id = var.workload_identity_provider_id
  display_name                       = "GitHub OIDC (deploy)"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  # main の deploy-app.yml から、production environment のジョブだけ許可する。
  attribute_condition = "assertion.repository == \"${var.github_repository}\" && assertion.workflow_ref == \"${var.github_repository}/.github/workflows/deploy-app.yml@refs/heads/main\" && assertion.environment == \"production\""

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# 夜間・手動停止用。deploy-stop.yml の workflow だけがトークンを交換できる。
resource "google_iam_workload_identity_pool_provider" "stop" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.stop.workload_identity_pool_id
  workload_identity_pool_provider_id = var.stop_workload_identity_provider_id
  display_name                       = "GitHub OIDC (stop)"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  # main の deploy-stop.yml から、手動（production）または夜間（production-nightly）だけ許可する。
  attribute_condition = "assertion.repository == \"${var.github_repository}\" && assertion.workflow_ref == \"${var.github_repository}/.github/workflows/deploy-stop.yml@refs/heads/main\" && (assertion.environment == \"production\" || assertion.environment == \"production-nightly\")"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Cloud SQL の起動・停止と Cloud Run の最小インスタンス変更だけの custom role。
# 配備（run.admin / artifactregistry.writer）は含めない。Cloud Run 更新のイメージ参照用に、
# images リポジトリの reader だけを別途付ける（下の stopper_images_reader）。
resource "google_project_iam_custom_role" "stop" {
  role_id     = var.nightly_stop_role_id
  title       = "remo-trace stop/start"
  description = "Cloud SQL の起動・停止と Cloud Run の最小インスタンス変更だけ"
  permissions = [
    "cloudsql.instances.get",
    "cloudsql.instances.update",
    "run.services.get",
    "run.services.update",
    "run.operations.get",
    # gcloud run services update --min-instances=0 が既存リビジョンを参照するため。
    "run.revisions.list",
  ]
}

resource "google_service_account" "deployer" {
  account_id   = var.github_deploy_service_account_id
  display_name = "GitHub Actions deploy"
}

resource "google_service_account" "stopper" {
  account_id   = var.stop_service_account_id
  display_name = "GitHub Actions stop/start"
}

resource "google_service_account_iam_member" "deployer_wif" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.deploy.name}/attribute.repository/${var.github_repository}"
}

resource "google_service_account_iam_member" "stopper_wif" {
  service_account_id = google_service_account.stopper.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.stop.name}/attribute.repository/${var.github_repository}"
}

# deploy workflow に必要な権限だけ。Cloud Run の配備とイメージ push。
resource "google_project_iam_member" "deployer_run_admin" {
  project = var.project_id
  role    = "roles/run.admin"
  member  = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_project_iam_member" "deployer_artifact_writer" {
  project = var.project_id
  role    = "roles/artifactregistry.writer"
  member  = "serviceAccount:${google_service_account.deployer.email}"
}

# 配備前に停止中の DB を起動するための最小権限（custom role）。
resource "google_project_iam_member" "deployer_stop_role" {
  project = var.project_id
  role    = google_project_iam_custom_role.stop.name
  member  = "serviceAccount:${google_service_account.deployer.email}"
}

# 停止用 SA は custom role と images リポジトリ限定の reader だけを持つ（配備権限は渡さない）。
resource "google_project_iam_member" "stopper_stop_role" {
  project = var.project_id
  role    = google_project_iam_custom_role.stop.name
  member  = "serviceAccount:${google_service_account.stopper.email}"
}

# Cloud Run の min-instances 更新はイメージ参照を伴うため、stop SA に images リポジトリの
# reader を付ける。_iam_member は非 authoritative なので、軍曹が手動で付けた同じ role を消さない。
# プロジェクト全体ではなく、images リポジトリだけに限定する。
resource "google_artifact_registry_repository_iam_member" "stopper_images_reader" {
  project    = var.project_id
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.stopper.email}"
}

# Cloud Run サービスに実行用 SA を指定するため（対象は実行用 SA だけに限定）。
resource "google_service_account_iam_member" "deployer_service_account_user" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.deployer.email}"
}

# stop も Cloud Run の min-instances を更新する際、実行用 SA で新しいリビジョンを
# 作るため actAs が必要（#294）。対象は実行用 SA だけに限定し、プロジェクト全体には
# 付けない。_iam_member は非 authoritative なので、軍曹が手動で付けた同じ role を消さない。
resource "google_service_account_iam_member" "stopper_service_account_user" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.stopper.email}"
}
