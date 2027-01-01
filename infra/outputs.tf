output "url" {
  description = "Address of the web page."
  value       = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "storage_account" {
  value = azurerm_storage_account.state.name
}

# The four values below go into the repository variables that the deploy workflow reads.
output "AZURE_CLIENT_ID" {
  value = azurerm_user_assigned_identity.deploy.client_id
}

output "AZURE_TENANT_ID" {
  value = azurerm_user_assigned_identity.deploy.tenant_id
}

output "AZURE_SUBSCRIPTION_ID" {
  value = var.subscription_id
}

output "AZURE_RESOURCE_GROUP" {
  value = azurerm_resource_group.main.name
}

# For the Databricks CLI: export DATABRICKS_HOST to this before `databricks bundle deploy`.
output "databricks_url" {
  value = "https://${azapi_resource.databricks.output.properties.workspaceUrl}"
}

output "lake_storage_account" {
  value = azurerm_storage_account.lake.name
}
