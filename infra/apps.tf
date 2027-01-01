locals {
  # Where the SQLite service keeps its database, models and state.json.
  storage_env = {
    STORAGE                   = "azure"
    AZURE_STORAGE_ACCOUNT_URL = azurerm_storage_account.state.primary_blob_endpoint
    AZURE_STORAGE_CONTAINER   = azurerm_storage_container.state.name
  }
  # Where the Databricks job publishes state.json. The web service reads it here since that
  # job took over on 1 January 2027. To go back, give the web service storage_env again.
  published_env = {
    STORAGE                   = "azure"
    AZURE_STORAGE_ACCOUNT_URL = azurerm_storage_account.lake.primary_blob_endpoint
    AZURE_STORAGE_CONTAINER   = azurerm_storage_container.publish.name
  }
}

# The web service. It only serves the page and state.json, so the smallest size is enough.
resource "azurerm_container_app" "api" {
  name                         = "${var.name}-api"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azapi_resource.environment.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.api.id]
  }

  ingress {
    external_enabled = true
    target_port      = 8080
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.api_min_replicas
    max_replicas = 1

    container {
      name   = "api"
      image  = var.image
      cpu    = 0.25
      memory = "0.5Gi"

      dynamic "env" {
        for_each = merge(local.published_env, {
          AZURE_CLIENT_ID = azurerm_user_assigned_identity.api.client_id
        })
        content {
          name  = env.key
          value = env.value
        }
      }

      liveness_probe {
        transport = "HTTP"
        port      = 8080
        path      = "/"
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.api_reads_state, azurerm_role_assignment.api_reads_published]
}

# The daily job on the SQLite store: fetch, score, check, retrain, forecast, publish.
resource "azurerm_container_app_job" "job" {
  name                         = "${var.name}-job"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = azurerm_resource_group.main.location
  container_app_environment_id = azapi_resource.environment.id
  replica_timeout_in_seconds   = 3600
  replica_retry_limit          = 1
  workload_profile_name        = "Consumption"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.job.id]
  }

  # The Databricks job keeps the record since 1 January 2027, so this job is only started by
  # hand. Two jobs running every morning would each keep their own record.
  dynamic "schedule_trigger_config" {
    for_each = var.job_scheduled ? [1] : []
    content {
      cron_expression          = var.job_schedule
      parallelism              = 1
      replica_completion_count = 1
    }
  }

  dynamic "manual_trigger_config" {
    for_each = var.job_scheduled ? [] : [1]
    content {
      parallelism              = 1
      replica_completion_count = 1
    }
  }

  # The one secret in the project. Only the job gets it, since the web service fetches nothing.
  secret {
    name  = "entsoe-token"
    value = var.entsoe_token
  }

  template {
    container {
      name    = "job"
      image   = var.image
      command = ["python", "-m", "elforecast.job"]
      cpu     = 1.0
      memory  = "2Gi"

      dynamic "env" {
        for_each = merge(local.storage_env, {
          AZURE_CLIENT_ID = azurerm_user_assigned_identity.job.client_id
        })
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name        = "ENTSO"
        secret_name = "entsoe-token"
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.job_writes_state]
}
