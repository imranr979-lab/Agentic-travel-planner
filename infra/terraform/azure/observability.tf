# Observability for the Travel Planner on Azure.
#
#   metrics  AKS managed Prometheus scrapes /metrics (PodMonitor in k8s/overlays/aks, Bearer METRICS_TOKEN)
#            -> data collection rule -> Azure Monitor workspace; alert rules = infra/observability/alert-rules.yaml -> action group email
#   traces   app -> OTLP -> collector sidecar -> Application Insights (azuremonitor exporter)
#   logs     container stdout (JSON) -> Container Insights -> Log Analytics; KQL queries and a log alert for security events
#   view     Azure Managed Grafana (Prometheus data source is wired automatically) | Application Insights | Log Analytics
#
# STATUS: applied in the Azure sandbox run (managed Prometheus, Managed Grafana, Application Insights, Log Analytics).

resource "azurerm_log_analytics_workspace" "law" {
  name                = "log-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
}
resource "azurerm_application_insights" "ai" {
  name                = "appi-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  workspace_id        = azurerm_log_analytics_workspace.law.id
  application_type    = "web"
}
resource "azurerm_monitor_workspace" "prom" {
  name                = "amw-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
}

# ---------------------------------------------------------------- Prometheus ingestion: DCE + DCR + association to the cluster
resource "azurerm_monitor_data_collection_endpoint" "prom" {
  name                = "dce-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  kind                = "Linux"
}
resource "azurerm_monitor_data_collection_rule" "prom" {
  name                        = "dcr-${var.name}-prometheus"
  location                    = azurerm_resource_group.rg.location
  resource_group_name         = azurerm_resource_group.rg.name
  data_collection_endpoint_id = azurerm_monitor_data_collection_endpoint.prom.id
  kind                        = "Linux"
  destinations {
    monitor_account {
      monitor_account_id = azurerm_monitor_workspace.prom.id
      name               = "prometheus"
    }
  }
  data_flow {
    streams      = ["Microsoft-PrometheusMetrics"]
    destinations = ["prometheus"]
  }
  data_sources {
    prometheus_forwarder {
      name    = "PrometheusDataSource"
      streams = ["Microsoft-PrometheusMetrics"]
    }
  }
}
resource "azurerm_monitor_data_collection_rule_association" "prom" {
  name                    = "dcra-${var.name}-prometheus"
  target_resource_id      = azurerm_kubernetes_cluster.aks.id
  data_collection_rule_id = azurerm_monitor_data_collection_rule.prom.id
}
resource "azurerm_monitor_data_collection_rule_association" "prom_endpoint" {
  target_resource_id          = azurerm_kubernetes_cluster.aks.id
  data_collection_endpoint_id = azurerm_monitor_data_collection_endpoint.prom.id
}

# ---------------------------------------------------------------- alert rules: the same file as every other platform
resource "azurerm_monitor_action_group" "email" {
  name                = "ag-${var.name}"
  resource_group_name = azurerm_resource_group.rg.name
  short_name          = "travel"
  email_receiver {
    name                    = "oncall"
    email_address           = var.alert_email
    use_common_alert_schema = true
  }
}
locals {
  alert_groups = yamldecode(file("${path.module}/../../observability/alert-rules.yaml")).groups
  # Prometheus "for: 5m" -> ISO 8601 "PT5M"; Azure also wants a severity 0-4
  iso = { for r in flatten([for g in local.alert_groups : g.rules]) : r.alert => try(upper("PT${r["for"]}"), null) }
  sev = { page = 1, ticket = 3 }
}
resource "azurerm_monitor_alert_prometheus_rule_group" "slo" {
  name                = "travel-planner"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  cluster_name        = azurerm_kubernetes_cluster.aks.name
  scopes              = [azurerm_monitor_workspace.prom.id]
  rule_group_enabled  = true
  interval            = "PT1M"
  description         = "Travel Planner SLO burn-rate, saturation and security alerts"

  dynamic "rule" {
    for_each = flatten([for g in local.alert_groups : g.rules])
    content {
      alert       = rule.value.alert
      expression  = rule.value.expr
      for         = local.iso[rule.value.alert]
      labels      = try(rule.value.labels, {})
      annotations = try(rule.value.annotations, {})
      severity    = lookup(local.sev, try(rule.value.labels.severity, "ticket"), 3)
      enabled     = true
      action {
        action_group_id = azurerm_monitor_action_group.email.id
      }
    }
  }
}

# ---------------------------------------------------------------- log alert: security events written by security.audit (JSON on stdout)
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "security" {
  name                 = "travel-planner-security-events"
  location             = azurerm_resource_group.rg.location
  resource_group_name  = azurerm_resource_group.rg.name
  scopes               = [azurerm_log_analytics_workspace.law.id]
  description          = "A tool call was denied or a secret was redacted from a response"
  severity             = 1
  evaluation_frequency = "PT5M"
  window_duration      = "PT5M"
  criteria {
    query                   = <<-KQL
      ContainerLogV2
      | where PodNamespace == "travel-planner"
      | where LogMessage has_any ("tool.denied", "guardrail.response_redacted")
    KQL
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0
  }
  action {
    action_groups = [azurerm_monitor_action_group.email.id]
  }
}

# ---------------------------------------------------------------- Managed Grafana (reads the Azure Monitor workspace automatically)
resource "azurerm_dashboard_grafana" "grafana" {
  name                              = "gf-${var.name}-${random_string.suffix.result}"
  resource_group_name               = azurerm_resource_group.rg.name
  location                          = azurerm_resource_group.rg.location
  grafana_major_version             = 12
  api_key_enabled                   = false
  deterministic_outbound_ip_enabled = false
  public_network_access_enabled     = true
  identity {
    type = "SystemAssigned"
  }
  azure_monitor_workspace_integrations {
    resource_id = azurerm_monitor_workspace.prom.id
  }
}
resource "azurerm_role_assignment" "grafana_reads_metrics" {
  scope                = azurerm_monitor_workspace.prom.id
  role_definition_name = "Monitoring Data Reader"
  principal_id         = azurerm_dashboard_grafana.grafana.identity[0].principal_id
}
resource "azurerm_role_assignment" "grafana_reads_subscription" {
  scope                = "/subscriptions/${var.subscription_id}"
  role_definition_name = "Monitoring Reader"
  principal_id         = azurerm_dashboard_grafana.grafana.identity[0].principal_id
}
resource "azurerm_role_assignment" "me_grafana_admin" {
  scope                = azurerm_dashboard_grafana.grafana.id
  role_definition_name = "Grafana Admin"
  principal_id         = data.azurerm_client_config.me.object_id
}

output "grafana_endpoint" { value = azurerm_dashboard_grafana.grafana.endpoint }
output "app_insights_connection_string" {
  value     = azurerm_application_insights.ai.connection_string
  sensitive = true
}
