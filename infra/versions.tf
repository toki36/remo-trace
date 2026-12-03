terraform {
  required_version = ">= 1.9.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.0"
    }
  }

  # state は軍曹が用意する GCS バケットに置く（初回に必須）。
  # 値は infra/backend.hcl.example をコピーした backend.hcl で渡す（コミットしない）。
  #   terraform init -backend-config=backend.hcl
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}
