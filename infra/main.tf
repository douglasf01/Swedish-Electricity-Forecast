terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
    azapi = {
      source  = "azure/azapi"
      version = "~> 2.0"
    }
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.80"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
  # Register only the services this project uses, listed below.
  resource_provider_registrations = "none"
}

# Only for the Container Apps environment, whose mode azurerm cannot set.
provider "azapi" {
  subscription_id            = var.subscription_id
  skip_provider_registration = true
}

resource "azurerm_resource_provider_registration" "used" {
  for_each = toset([
    "Microsoft.App",
    "Microsoft.Databricks",
    "Microsoft.ManagedIdentity",
    "Microsoft.OperationalInsights",
    "Microsoft.Storage",
  ])
  name = each.key
}

resource "azurerm_resource_group" "main" {
  name     = var.name
  location = var.location
}

# Storage account names are global, so a random suffix keeps this one unique.
resource "random_string" "suffix" {
  length  = 6
  upper   = false
  special = false
}

resource "azurerm_storage_account" "state" {
  name                            = "${var.name}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false

  depends_on = [azurerm_resource_provider_registration.used]
}

# Holds the SQLite database, the model files and state.json.
resource "azurerm_storage_container" "state" {
  name                  = "state"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

resource "azurerm_log_analytics_workspace" "logs" {
  name                = "${var.name}-logs"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "PerGB2018"
  retention_in_days   = 30

  depends_on = [azurerm_resource_provider_registration.used]
}

# A standard environment. The mode is set explicitly because an environment created without
# it came out as Express in this subscription, and Express cannot run jobs. azurerm has no
# argument for the mode, hence azapi. The Consumption profile is billed per use and has no
# fixed cost.
resource "azapi_resource" "environment" {
  type      = "Microsoft.App/managedEnvironments@2026-07-01"
  name      = "${var.name}-env"
  parent_id = azurerm_resource_group.main.id
  location  = azurerm_resource_group.main.location

  body = {
    properties = {
      environmentMode = "WorkloadProfiles"
      workloadProfiles = [{
        name                = "Consumption"
        workloadProfileType = "Consumption"
      }]
      appLogsConfiguration = {
        destination = "log-analytics"
        logAnalyticsConfiguration = {
          customerId = azurerm_log_analytics_workspace.logs.workspace_id
          # The platform needs the workspace key to write logs. Terraform hides it in its output.
          sharedKey = azurerm_log_analytics_workspace.logs.primary_shared_key
        }
      }
    }
  }

  # The azapi release may be older than this API version.
  schema_validation_enabled = false

  depends_on = [azurerm_resource_provider_registration.used]
}
