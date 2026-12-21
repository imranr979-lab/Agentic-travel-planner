# Travel Planner on Azure: AKS + ACR + PostgreSQL Flexible Server (private) + workload identity.
# Observability is in observability.tf (Azure Monitor managed Prometheus, Managed Grafana, Application Insights).
# STATUS: applied to a sandbox subscription and destroyed the same day (see wiki/Deployment-on-Azure.md for the results).
# Use a sandbox subscription, run `terraform destroy` the same day, and keep terraform.tfvars / state out of git.

terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

variable "subscription_id" { description = "Azure subscription id (sandbox)" }
variable "location" { default = "eastus2" }
variable "name" {
  description = "Base name, lowercase letters and digits only (used for the registry name)"
  default     = "travelplanner"
}
variable "sandbox" {
  description = "true: smallest SKUs, no HA, no purge protection. false: production defaults"
  type        = bool
  default     = true
}
variable "alert_email" { description = "Receives Azure Monitor alerts" }
variable "github_repo" {
  description = "owner/repo allowed to push images through workload identity federation"
  default     = "imranr979-lab/Agentic-travel-planner"
}
variable "node_vm_size" { default = "Standard_D2s_v6" }
variable "enable_managed_db" {
  description = "Create the PostgreSQL Flexible Server. Set false where the region offers none to this subscription (the sandbox then uses the in-cluster database overlay)"
  type        = bool
  default     = true
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
}

data "azurerm_client_config" "me" {}

resource "azurerm_resource_group" "rg" {
  name     = "rg-${var.name}"
  location = var.location
}

# ---------------------------------------------------------------- network
resource "azurerm_virtual_network" "vnet" {
  name                = "vnet-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  address_space       = ["10.40.0.0/16"]
}
resource "azurerm_subnet" "aks" {
  name                 = "aks"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = ["10.40.0.0/20"]
}
resource "azurerm_subnet" "db" {
  name                 = "db"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = ["10.40.16.0/24"]
  delegation {
    name = "postgres"
    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}
resource "azurerm_private_dns_zone" "db" {
  name                = "${var.name}.private.postgres.database.azure.com"
  resource_group_name = azurerm_resource_group.rg.name
}
resource "azurerm_private_dns_zone_virtual_network_link" "db" {
  name                  = "db"
  resource_group_name   = azurerm_resource_group.rg.name
  private_dns_zone_name = azurerm_private_dns_zone.db.name
  virtual_network_id    = azurerm_virtual_network.vnet.id
}

# ---------------------------------------------------------------- registry
resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}
resource "azurerm_container_registry" "acr" {
  name                = "${var.name}${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  sku                 = var.sandbox ? "Basic" : "Premium"
  admin_enabled       = false
}

# ---------------------------------------------------------------- database
resource "random_password" "db" {
  length  = 32
  special = false
}
resource "azurerm_postgresql_flexible_server" "db" {
  count                         = var.enable_managed_db ? 1 : 0
  name                          = "${var.name}-${random_string.suffix.result}"
  resource_group_name           = azurerm_resource_group.rg.name
  location                      = azurerm_resource_group.rg.location
  version                       = "16"
  delegated_subnet_id           = azurerm_subnet.db.id
  private_dns_zone_id           = azurerm_private_dns_zone.db.id
  public_network_access_enabled = false
  administrator_login           = "travel"
  administrator_password        = random_password.db.result
  sku_name                      = var.sandbox ? "B_Standard_B1ms" : "GP_Standard_D2s_v3"
  storage_mb                    = 32768
  backup_retention_days         = var.sandbox ? 7 : 14
  zone                          = "1"
  depends_on                    = [azurerm_private_dns_zone_virtual_network_link.db]
  dynamic "high_availability" {
    for_each = var.sandbox ? [] : [1]
    content {
      mode                      = "ZoneRedundant"
      standby_availability_zone = "2"
    }
  }
}
resource "azurerm_postgresql_flexible_server_database" "travel" {
  count     = var.enable_managed_db ? 1 : 0
  name      = "travel"
  server_id = azurerm_postgresql_flexible_server.db[0].id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# ---------------------------------------------------------------- AKS (workload identity, managed Prometheus, Container Insights, ingress add-on)
resource "azurerm_kubernetes_cluster" "aks" {
  name                      = "aks-${var.name}"
  location                  = azurerm_resource_group.rg.location
  resource_group_name       = azurerm_resource_group.rg.name
  dns_prefix                = var.name
  sku_tier                  = var.sandbox ? "Free" : "Standard"
  oidc_issuer_enabled       = true
  workload_identity_enabled = true
  local_account_disabled    = false

  default_node_pool {
    name                 = "system"
    vm_size              = var.node_vm_size
    vnet_subnet_id       = azurerm_subnet.aks.id
    auto_scaling_enabled = true
    # Free-trial quota is 4 regional vCPUs = two Standard_D2s_v6 nodes, so the sandbox cannot autoscale past 2.
    min_count = 2
    max_count = var.sandbox ? 2 : 6
    zones     = var.sandbox ? null : ["1", "2", "3"]
  }
  identity {
    type = "SystemAssigned"
  }
  network_profile {
    network_plugin = "azure"
    network_policy = "azure"
  }
  # Ingress: either the application routing add-on (nginx) or, with enable_waf, Application Gateway + WAF through AGIC.
  dynamic "web_app_routing" {
    for_each = var.enable_waf ? [] : [1]
    content {
      dns_zone_ids = []
    }
  }
  dynamic "ingress_application_gateway" {
    for_each = var.enable_waf ? [1] : []
    content {
      gateway_id = azurerm_application_gateway.waf[0].id
    }
  }
  oms_agent {
    log_analytics_workspace_id      = azurerm_log_analytics_workspace.law.id
    msi_auth_for_monitoring_enabled = true
  }
  monitor_metrics {} # managed Prometheus collection (the DCR/DCRA in observability.tf send it to the Azure Monitor workspace)
}
resource "azurerm_role_assignment" "aks_pull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.aks.kubelet_identity[0].object_id
}

# ---------------------------------------------------------------- identity for the pods (no secrets in the cluster for Azure calls)
resource "azurerm_user_assigned_identity" "app" {
  name                = "id-${var.name}-app"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}
resource "azurerm_federated_identity_credential" "app" {
  name                      = "aks-travel-planner"
  user_assigned_identity_id = azurerm_user_assigned_identity.app.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = azurerm_kubernetes_cluster.aks.oidc_issuer_url
  subject                   = "system:serviceaccount:travel-planner:travel-planner"
}

# CI identity: GitHub Actions pushes images with OIDC federation (no stored password)
resource "azurerm_user_assigned_identity" "ci" {
  name                = "id-${var.name}-ci"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}
resource "azurerm_federated_identity_credential" "ci" {
  name                      = "github-main"
  user_assigned_identity_id = azurerm_user_assigned_identity.ci.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = "https://token.actions.githubusercontent.com"
  subject                   = "repo:${var.github_repo}:ref:refs/heads/main"
}
resource "azurerm_role_assignment" "ci_push" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPush"
  principal_id         = azurerm_user_assigned_identity.ci.principal_id
}
resource "azurerm_role_assignment" "ci_aks" {
  scope                = azurerm_kubernetes_cluster.aks.id
  role_definition_name = "Azure Kubernetes Service Cluster User Role"
  principal_id         = azurerm_user_assigned_identity.ci.principal_id
}

output "resource_group" { value = azurerm_resource_group.rg.name }
output "cluster_name" { value = azurerm_kubernetes_cluster.aks.name }
output "acr_name" { value = azurerm_container_registry.acr.name }
output "acr_login_server" { value = azurerm_container_registry.acr.login_server }
output "app_identity_client_id" { value = azurerm_user_assigned_identity.app.client_id }
output "ci_identity_client_id" { value = azurerm_user_assigned_identity.ci.client_id }
output "tenant_id" { value = data.azurerm_client_config.me.tenant_id }
output "database_host" { value = var.enable_managed_db ? azurerm_postgresql_flexible_server.db[0].fqdn : null }
output "database_url_hint" { value = var.enable_managed_db ? "postgresql://travel:<password>@${azurerm_postgresql_flexible_server.db[0].fqdn}:5432/travel?sslmode=require   (password: terraform output -raw db_password)" : null }
output "db_password" {
  value     = random_password.db.result
  sensitive = true
}
