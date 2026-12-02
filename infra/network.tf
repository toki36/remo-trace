# Cloud SQL をプライベート IP で置くための最小のネットワーク。
# パブリック IPv4 を付けない（待機中の IPv4 課金を避ける）。
resource "google_compute_network" "db" {
  name                    = "${var.project_id}-remo-trace-db"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "db" {
  name                     = "remo-trace-db"
  ip_cidr_range            = "10.8.0.0/24"
  region                   = var.region
  network                  = google_compute_network.db.id
  private_ip_google_access = true
}

resource "google_compute_global_address" "private_services" {
  name          = "remo-trace-private-services"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.db.id
}

# サービスネットワーキング（servicenetworking.googleapis.com）の有効化が前提。
resource "google_service_networking_connection" "private_services" {
  network                 = google_compute_network.db.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.private_services.name]
}
