# One identity per part, each with the least it needs. Nothing uses a key or a password.

# The daily job reads and writes the state container.
resource "azurerm_user_assigned_identity" "job" {
  name                = "${var.name}-job"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  depends_on = [azurerm_resource_provider_registration.used]
}

resource "azurerm_role_assignment" "job_writes_state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.job.principal_id
}

# The web service can only read it.
resource "azurerm_user_assigned_identity" "api" {
  name                = "${var.name}-api"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  depends_on = [azurerm_resource_provider_registration.used]
}

resource "azurerm_role_assignment" "api_reads_state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

# GitHub Actions deploys as this identity. It trusts only the main branch of one repository,
# and its rights end at this resource group.
resource "azurerm_user_assigned_identity" "deploy" {
  name                = "${var.name}-deploy"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  depends_on = [azurerm_resource_provider_registration.used]
}

resource "azurerm_federated_identity_credential" "github_main" {
  name      = "github-main"
  parent_id = azurerm_user_assigned_identity.deploy.id
  issuer    = "https://token.actions.githubusercontent.com"
  subject   = "repo:${var.github_repo}:ref:refs/heads/main"
  audience  = ["api://AzureADTokenExchange"]
}

resource "azurerm_role_assignment" "deploy_manages_group" {
  scope                = azurerm_resource_group.main.id
  role_definition_name = "Contributor"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
}
