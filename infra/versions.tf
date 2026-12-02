terraform {
  required_version = ">= 1.9.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.0"
    }
  }

  # state は軍曹が用意する GCS バケットに置く（環境ごとに変える）。
  # 値はリポジトリに書かない。
  # backend "gcs" {
  #   bucket = "YOUR_PROJECT_ID-tfstate"
  #   prefix = "remo-trace"
  # }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
