# Edge protection: Application Gateway WAF_v2 in front of the cluster, wired to AKS through the AGIC add-on.
# Off by default. Costs roughly 0.45 USD per hour while it exists: apply, test, destroy the same day.
#
# Rule order matters (lesson from the GCP run, where a catch-all throttle placed first shadowed the WAF rule):
# custom rules are evaluated first, in ascending priority, and managed (OWASP) rules after them.
# So every custom rule here only BLOCKS. A custom "Allow" rule would exempt matching traffic from the OWASP XSS/SQLi checks.

variable "enable_waf" {
  description = "Create an Application Gateway WAF_v2 and route the cluster ingress through it (AGIC)"
  type        = bool
  default     = false
}
variable "allowed_ip_cidr" {
  description = "Sandbox IP lock: only this CIDR (for example 203.0.113.7/32) may reach the gateway. Empty = open to the internet."
  type        = string
  default     = ""
}
variable "waf_mode" {
  type    = string
  default = "Prevention"
}

resource "azurerm_subnet" "appgw" {
  count                = var.enable_waf ? 1 : 0
  name                 = "appgw"
  resource_group_name  = azurerm_resource_group.rg.name
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = ["10.40.17.0/24"]
}

resource "azurerm_public_ip" "waf" {
  count               = var.enable_waf ? 1 : 0
  name                = "pip-${var.name}-waf"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  allocation_method   = "Static"
  sku                 = "Standard"
}

resource "azurerm_web_application_firewall_policy" "waf" {
  count               = var.enable_waf ? 1 : 0
  name                = "wafpol-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name

  policy_settings {
    enabled                     = true
    mode                        = var.waf_mode
    request_body_check          = true
    max_request_body_size_in_kb = 128
    file_upload_limit_in_mb     = 10
  }

  managed_rules {
    managed_rule_set {
      type    = "OWASP"
      version = "3.2"
    }
  }

  dynamic "custom_rules" {
    for_each = var.allowed_ip_cidr == "" ? [] : [1]
    content {
      name      = "BlockAllExceptMyIp"
      priority  = 10
      rule_type = "MatchRule"
      action    = "Block"
      match_conditions {
        match_variables {
          variable_name = "RemoteAddr"
        }
        operator           = "IPMatch"
        negation_condition = true
        match_values       = [var.allowed_ip_cidr]
      }
    }
  }

  custom_rules {
    name                 = "RateLimitPerClient"
    priority             = 20
    rule_type            = "RateLimitRule"
    action               = "Block"
    rate_limit_duration  = "OneMin"
    rate_limit_threshold = 600
    group_rate_limit_by  = "ClientAddr"
    match_conditions {
      match_variables {
        variable_name = "RequestUri"
      }
      operator     = "Contains"
      match_values = ["/"]
    }
  }
}

# The gateway starts with one placeholder listener/backend; AGIC owns those blocks afterwards (ignore_changes).
resource "azurerm_application_gateway" "waf" {
  count               = var.enable_waf ? 1 : 0
  name                = "agw-${var.name}"
  location            = azurerm_resource_group.rg.location
  resource_group_name = azurerm_resource_group.rg.name
  firewall_policy_id  = azurerm_web_application_firewall_policy.waf[0].id

  sku {
    name = "WAF_v2"
    tier = "WAF_v2"
  }
  autoscale_configuration {
    min_capacity = 1
    max_capacity = 2
  }
  gateway_ip_configuration {
    name      = "gateway-ip"
    subnet_id = azurerm_subnet.appgw[0].id
  }
  frontend_port {
    name = "http"
    port = 80
  }
  frontend_ip_configuration {
    name                 = "public"
    public_ip_address_id = azurerm_public_ip.waf[0].id
  }
  backend_address_pool {
    name = "placeholder"
  }
  backend_http_settings {
    name                  = "placeholder"
    cookie_based_affinity = "Disabled"
    port                  = 80
    protocol              = "Http"
    request_timeout       = 180
  }
  http_listener {
    name                           = "placeholder"
    frontend_ip_configuration_name = "public"
    frontend_port_name             = "http"
    protocol                       = "Http"
  }
  request_routing_rule {
    name                       = "placeholder"
    rule_type                  = "Basic"
    priority                   = 100
    http_listener_name         = "placeholder"
    backend_address_pool_name  = "placeholder"
    backend_http_settings_name = "placeholder"
  }

  lifecycle {
    ignore_changes = [backend_address_pool, backend_http_settings, http_listener, probe, request_routing_rule, frontend_port, url_path_map, redirect_configuration, tags]
  }
}

# AGIC (the add-on identity) must manage the gateway; the CLI grants these automatically, Terraform does not.
locals {
  agic_principal = var.enable_waf ? azurerm_kubernetes_cluster.aks.ingress_application_gateway[0].ingress_application_gateway_identity[0].object_id : null
}
resource "azurerm_role_assignment" "agic_gateway" {
  count                = var.enable_waf ? 1 : 0
  scope                = azurerm_application_gateway.waf[0].id
  role_definition_name = "Contributor"
  principal_id         = local.agic_principal
}
resource "azurerm_role_assignment" "agic_rg" {
  count                = var.enable_waf ? 1 : 0
  scope                = azurerm_resource_group.rg.id
  role_definition_name = "Reader"
  principal_id         = local.agic_principal
}
resource "azurerm_role_assignment" "agic_subnet" {
  count                = var.enable_waf ? 1 : 0
  scope                = azurerm_subnet.appgw[0].id
  role_definition_name = "Network Contributor"
  principal_id         = local.agic_principal
}

# WAF and access logs -> Log Analytics (evidence: AzureDiagnostics | where Category == "ApplicationGatewayFirewallLog")
resource "azurerm_monitor_diagnostic_setting" "waf" {
  count                      = var.enable_waf ? 1 : 0
  name                       = "waf-to-law"
  target_resource_id         = azurerm_application_gateway.waf[0].id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.law.id
  enabled_log {
    category = "ApplicationGatewayFirewallLog"
  }
  enabled_log {
    category = "ApplicationGatewayAccessLog"
  }
}

output "waf_public_ip" {
  value = var.enable_waf ? azurerm_public_ip.waf[0].ip_address : null
}
