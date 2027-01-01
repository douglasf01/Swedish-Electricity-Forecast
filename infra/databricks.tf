# The lakehouse: a Databricks workspace, the storage account its tables live in, and the
# identity Databricks uses to reach that account. See lake.tf for what is defined inside the
# workspace.

# A serverless workspace has no virtual machines, network or NAT gateway in this subscription,
# so it costs nothing while no job runs and needs none of the core quota that Azure for Students
# caps. azurerm cannot ask for the compute mode, hence azapi.
resource "azapi_resource" "databricks" {
  type      = "Microsoft.Databricks/workspaces@2026-01-01"
  name      = "${var.name}-lake"
  parent_id = azurerm_resource_group.main.id
  location  = azurerm_resource_group.main.location

  body = {
    # Azure refuses a workspace without a pricing tier. Unity Catalog needs premium.
    sku = {
      name = "premium"
    }
    properties = {
      computeMode         = "Serverless"
      publicNetworkAccess = "Enabled"
    }
  }

  # The azapi release may be older than this API version.
  schema_validation_enabled = false
  response_export_values    = ["properties.workspaceUrl", "properties.workspaceId"]

  depends_on = [azurerm_resource_provider_registration.used]
}

# Delta tables need a storage account with a hierarchical namespace, which the account that
# holds the SQLite database does not have.
resource "azurerm_storage_account" "lake" {
  name                            = "${var.name}lake${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  is_hns_enabled                  = true
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false

  depends_on = [azurerm_resource_provider_registration.used]
}

# The tables and the model files.
resource "azurerm_storage_container" "lake" {
  name                  = "lake"
  storage_account_id    = azurerm_storage_account.lake.id
  container_access_type = "private"
}

# Only state.json, so the web service can be given this container and nothing else.
resource "azurerm_storage_container" "publish" {
  name                  = "publish"
  storage_account_id    = azurerm_storage_account.lake.id
  container_access_type = "private"
}

# The managed identity Databricks reads and writes the lake as. No key or connection string.
resource "azurerm_databricks_access_connector" "lake" {
  name                = "${var.name}-lake"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  identity {
    type = "SystemAssigned"
  }

  depends_on = [azurerm_resource_provider_registration.used]
}

resource "azurerm_role_assignment" "databricks_writes_lake" {
  scope                = azurerm_storage_account.lake.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_databricks_access_connector.lake.identity[0].principal_id
}

resource "azurerm_role_assignment" "api_reads_published" {
  scope                = azurerm_storage_container.publish.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}
