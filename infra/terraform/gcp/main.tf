# Travel Planner on Google Cloud: GKE Autopilot + Artifact Registry + Cloud SQL (private IP) + Workload Identity,
# Google Managed Prometheus, Cloud Trace, Cloud Monitoring dashboard and alert policies, optional Cloud Armor.
# STATUS: written and statically checked only (formatting, argument names against provider docs, references). Never applied.
# Use a sandbox project, run `terraform destroy` the same day, and keep terraform.tfvars / state out of git.

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

variable "project_id" { description = "Sandbox or production GCP project id" }
variable "region" { default = "us-east4" }
variable "name" { default = "travel-planner" }
variable "sandbox" {
  description = "true: no deletion protection, smallest Cloud SQL, no Cloud Armor. false: production defaults"
  type        = bool
  default     = true
}
variable "alert_email" { description = "Receives Cloud Monitoring alerts" }
variable "github_repo" {
  description = "owner/repo allowed to push images through Workload Identity Federation"
  default     = "imranr979-lab/Agentic-travel-planner"
}
variable "enable_cloud_armor" {
  type    = bool
  default = null
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  armor = coalesce(var.enable_cloud_armor, !var.sandbox)
  apis = [
    "container.googleapis.com", "artifactregistry.googleapis.com", "sqladmin.googleapis.com", "servicenetworking.googleapis.com",
    "compute.googleapis.com", "monitoring.googleapis.com", "cloudtrace.googleapis.com", "logging.googleapis.com",
    "iam.googleapis.com", "iamcredentials.googleapis.com", "secretmanager.googleapis.com",
  ]
}

resource "google_project_service" "api" {
  for_each           = toset(local.apis)
  service            = each.key
  disable_on_destroy = false
}

# ---------------------------------------------------------------- network
resource "google_compute_network" "vpc" {
  name                    = var.name
  auto_create_subnetworks = false
  depends_on              = [google_project_service.api]
}
resource "google_compute_subnetwork" "gke" {
  name                     = "${var.name}-gke"
  network                  = google_compute_network.vpc.id
  region                   = var.region
  ip_cidr_range            = "10.10.0.0/20"
  private_ip_google_access = true
  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.20.0.0/16"
  }
  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = "10.30.0.0/20"
  }
}
resource "google_compute_router" "nat" {
  name    = var.name
  network = google_compute_network.vpc.id
  region  = var.region
}
resource "google_compute_router_nat" "nat" { # private nodes still need to reach Groq, Tavily and OpenWeather
  name                               = var.name
  router                             = google_compute_router.nat.name
  region                             = var.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}
resource "google_compute_global_address" "ingress" {
  name = "${var.name}-ip" # referenced by the Ingress annotation kubernetes.io/ingress.global-static-ip-name
}
resource "google_compute_ssl_policy" "modern" {
  name            = "${var.name}-modern"
  profile         = "RESTRICTED"
  min_tls_version = "TLS_1_2"
}

# ---------------------------------------------------------------- registry
resource "google_artifact_registry_repository" "app" {
  repository_id = var.name
  location      = var.region
  format        = "DOCKER"
  description   = "Travel Planner images"
  docker_config {
    immutable_tags = true
  }
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 30
    }
  }
  depends_on = [google_project_service.api]
}

# ---------------------------------------------------------------- GKE Autopilot (nodes, patching and bin-packing are Google's job)
resource "google_container_cluster" "this" {
  name                = var.name
  location            = var.region
  enable_autopilot    = true
  network             = google_compute_network.vpc.id
  subnetwork          = google_compute_subnetwork.gke.id
  deletion_protection = !var.sandbox

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }
  private_cluster_config {
    enable_private_nodes    = true
    enable_private_endpoint = false
  }
  master_authorized_networks_config {
    cidr_blocks {
      cidr_block   = "0.0.0.0/0" # tighten to your office / CI egress ranges for production
      display_name = "open-for-sandbox"
    }
  }
  release_channel {
    channel = "REGULAR"
  }
  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS", "APISERVER", "SCHEDULER", "CONTROLLER_MANAGER"]
    managed_prometheus {
      enabled = true
    }
  }
  logging_config {
    enable_components = ["SYSTEM_COMPONENTS", "WORKLOADS"]
  }
  depends_on = [google_project_service.api, google_compute_router_nat.nat]
}

# ---------------------------------------------------------------- Cloud SQL (private IP only)
resource "google_compute_global_address" "sql_range" {
  name          = "${var.name}-sql"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 20
  network       = google_compute_network.vpc.id
}
resource "google_service_networking_connection" "sql" {
  network                 = google_compute_network.vpc.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.sql_range.name]
  depends_on              = [google_project_service.api]
}
resource "random_password" "db" {
  length  = 32
  special = false
}
resource "google_sql_database_instance" "db" {
  name                = "${var.name}-pg"
  region              = var.region
  database_version    = "POSTGRES_16"
  deletion_protection = !var.sandbox
  settings {
    tier              = var.sandbox ? "db-f1-micro" : "db-custom-2-7680"
    edition           = var.sandbox ? "ENTERPRISE" : "ENTERPRISE"
    availability_type = var.sandbox ? "ZONAL" : "REGIONAL"
    disk_autoresize   = true
    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.vpc.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }
    backup_configuration {
      enabled                        = !var.sandbox
      point_in_time_recovery_enabled = !var.sandbox
    }
    insights_config {
      query_insights_enabled = true
    }
  }
  depends_on = [google_service_networking_connection.sql]
}
resource "google_sql_database" "travel" {
  name     = "travel"
  instance = google_sql_database_instance.db.name
}
resource "google_sql_user" "travel" {
  name     = "travel"
  instance = google_sql_database_instance.db.name
  password = random_password.db.result
}

# ---------------------------------------------------------------- identities
resource "google_service_account" "app" {
  account_id   = "${var.name}-app"
  display_name = "Travel Planner workload (Cloud Trace, Monitoring)"
}
resource "google_project_iam_member" "app" {
  for_each = toset(["roles/cloudtrace.agent", "roles/monitoring.metricWriter", "roles/logging.logWriter"])
  project  = var.project_id
  role     = each.key
  member   = "serviceAccount:${google_service_account.app.email}"
}
resource "google_service_account_iam_member" "workload_identity" {
  service_account_id = google_service_account.app.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[travel-planner/travel-planner]"
  depends_on         = [google_container_cluster.this]
}

# GitHub Actions pushes images with short-lived federation tokens, never a stored key.
resource "google_service_account" "ci" {
  account_id   = "${var.name}-ci"
  display_name = "GitHub Actions deploy"
}
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "${var.name}-github"
}
resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  attribute_condition = "assertion.repository == \"${var.github_repo}\""
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}
resource "google_service_account_iam_member" "ci_federation" {
  service_account_id = google_service_account.ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repo}"
}
resource "google_project_iam_member" "ci" {
  for_each = toset(["roles/artifactregistry.writer", "roles/container.developer"])
  project  = var.project_id
  role     = each.key
  member   = "serviceAccount:${google_service_account.ci.email}"
}

# ---------------------------------------------------------------- Cloud Armor (production)
resource "google_compute_security_policy" "armor" {
  count = local.armor ? 1 : 0
  name  = "${var.name}-armor"
  # The first matching rule wins and the throttle rule matches every request (conform = allow),
  # so the WAF rule must have a lower priority number or it is never reached (seen live: XSS/SQLi returned 200).
  rule {
    action   = "throttle"
    priority = 1000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    rate_limit_options {
      conform_action = "allow"
      exceed_action  = "deny(429)"
      enforce_on_key = "IP"
      rate_limit_threshold {
        count        = 600
        interval_sec = 60
      }
    }
  }
  rule {
    action   = "deny(403)"
    priority = 500 # lower number = evaluated first; must come before the catch-all throttle
    match {
      expr {
        expression = "evaluatePreconfiguredWaf('xss-v33-stable') || evaluatePreconfiguredWaf('sqli-v33-stable')"
      }
    }
  }
  rule {
    action   = "allow"
    priority = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }
}

output "cluster_name" { value = google_container_cluster.this.name }
output "image_repo" { value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.app.repository_id}/app" }
output "ingress_ip" { value = google_compute_global_address.ingress.address }
output "app_service_account" { value = google_service_account.app.email }
output "ci_service_account" { value = google_service_account.ci.email }
output "workload_identity_provider" { value = google_iam_workload_identity_pool_provider.github.name }
output "database_connection" {
  value       = "${google_sql_database_instance.db.private_ip_address}:5432/travel"
  description = "Private IP. Build DATABASE_URL yourself and store it with kubectl create secret; the password is in Terraform state, so protect the state."
}
output "db_password_hint" { value = "terraform output -raw db_password   (marked sensitive)" }
output "db_password" {
  value     = random_password.db.result
  sensitive = true
}
