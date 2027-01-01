# What is defined inside the Databricks workspace: the catalog with its four schemas, the two
# volumes for files, and the secret scope with the ENTSO-E token.
#
# The provider signs in through the Azure CLI, as the person who runs Terraform. It can only be
# configured once the workspace exists, so the first apply is in two steps, see the README.
provider "databricks" {
  host                        = "https://${azapi_resource.databricks.output.properties.workspaceUrl}"
  azure_workspace_resource_id = azapi_resource.databricks.id
}

# Lets Unity Catalog use the access connector's identity.
resource "databricks_storage_credential" "lake" {
  name    = "${var.name}-lake"
  comment = "The managed identity of the access connector ${azurerm_databricks_access_connector.lake.name}"

  azure_managed_identity {
    access_connector_id = azurerm_databricks_access_connector.lake.id
  }

  depends_on = [azurerm_role_assignment.databricks_writes_lake]
}

resource "databricks_external_location" "lake" {
  name            = "${var.name}-lake"
  url             = "abfss://${azurerm_storage_container.lake.name}@${azurerm_storage_account.lake.name}.dfs.core.windows.net/"
  credential_name = databricks_storage_credential.lake.name
}

resource "databricks_external_location" "publish" {
  name            = "${var.name}-publish"
  url             = "abfss://${azurerm_storage_container.publish.name}@${azurerm_storage_account.lake.name}.dfs.core.windows.net/"
  credential_name = databricks_storage_credential.lake.name
}

# Every managed table and volume of the catalog is stored in the lake container.
resource "databricks_catalog" "main" {
  name         = var.name
  comment      = "Swedish Electricity Forecast"
  storage_root = databricks_external_location.lake.url
}

# bronze: as fetched. silver: the newest value per hour. gold: model inputs. record: models,
# forecasts, scores and events.
resource "databricks_schema" "lake" {
  for_each     = toset(["bronze", "silver", "gold", "record"])
  catalog_name = databricks_catalog.main.name
  name         = each.key
}

# The model files and the job's own copy of state.json.
resource "databricks_volume" "files" {
  catalog_name = databricks_catalog.main.name
  schema_name  = databricks_schema.lake["record"].name
  name         = "files"
  volume_type  = "MANAGED"
}

# The root of the publish container, which is all the web service can read.
resource "databricks_volume" "publish" {
  catalog_name     = databricks_catalog.main.name
  schema_name      = databricks_schema.lake["record"].name
  name             = "publish"
  volume_type      = "EXTERNAL"
  storage_location = databricks_external_location.publish.url
}

# The token is read from terraform.tfvars, like the Container Apps job's copy of it.
resource "databricks_secret_scope" "main" {
  name = var.name
}

resource "databricks_secret" "entsoe_token" {
  scope        = databricks_secret_scope.main.name
  key          = "entsoe-token"
  string_value = var.entsoe_token
}
