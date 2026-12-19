# Azure AI Content Safety (text categories + Prompt Shields) for the app's input and output.
# The app calls it when GUARDRAIL_PROVIDER includes "azure". Access is by managed identity: key authentication is
# disabled, so there is no key to leak or rotate. Off by default; destroy it with the sandbox.

variable "enable_content_safety" {
  description = "Create an Azure AI Content Safety resource and let the app identity call it"
  type        = bool
  default     = false
}

resource "azurerm_cognitive_account" "content_safety" {
  count                         = var.enable_content_safety ? 1 : 0
  name                          = "cs-${var.name}-${random_string.suffix.result}"
  location                      = azurerm_resource_group.rg.location
  resource_group_name           = azurerm_resource_group.rg.name
  kind                          = "ContentSafety"
  sku_name                      = "S0"
  custom_subdomain_name         = "cs-${var.name}-${random_string.suffix.result}" # required for Entra ID (token) authentication
  local_auth_enabled            = false                                           # keys off: managed identity only
  public_network_access_enabled = true                                            # sandbox; use a private endpoint in production
}

resource "azurerm_role_assignment" "app_content_safety" {
  count                = var.enable_content_safety ? 1 : 0
  scope                = azurerm_cognitive_account.content_safety[0].id
  role_definition_name = "Cognitive Services User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

output "content_safety_endpoint" {
  description = "Set AZURE_CONTENT_SAFETY_ENDPOINT to this and GUARDRAIL_PROVIDER=azure in the app's config"
  value       = var.enable_content_safety ? azurerm_cognitive_account.content_safety[0].endpoint : null
}
