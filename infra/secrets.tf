# 秘密の「器」だけを作る。値は軍曹が `gcloud secrets versions add` で入れる。
# 値・鍵は Terraform・state・リポジトリに入れない。
resource "google_secret_manager_secret" "this" {
  for_each = toset(var.secret_names)

  secret_id = each.value

  replication {
    auto {}
  }
}
