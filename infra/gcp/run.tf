# The web service. It only serves the page and state.json, so the smallest size is enough.
resource "google_cloud_run_v2_service" "api" {
  name                = "${var.name}-api"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.api.email
    timeout         = "30s"

    scaling {
      min_instance_count = var.api_min_instances
      max_instance_count = 1
    }

    containers {
      image = local.placeholder_service
      ports {
        container_port = 8080
      }
      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true # billed only while a request is being served
      }
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].containers[0].image, client, client_version]
  }
  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.api.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# The daily job: fetch, score, check, retrain, forecast, publish.
resource "google_cloud_run_v2_job" "job" {
  name                = "${var.name}-job"
  location            = var.region
  deletion_protection = false

  template {
    template {
      service_account = google_service_account.job.email
      timeout         = "3600s"
      max_retries     = 1

      containers {
        image   = local.placeholder_job
        command = ["python", "-m", "elforecast.job"]
        resources {
          limits = {
            cpu    = "1"
            memory = "2Gi" # the working files live in memory on Cloud Run
          }
        }
        dynamic "env" {
          for_each = local.env
          content {
            name  = env.key
            value = env.value
          }
        }
        env {
          name = "ENTSO"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.entsoe_token.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].template[0].containers[0].image, client, client_version]
  }
  depends_on = [google_secret_manager_secret_iam_member.job_reads_token]
}

# Starts the job every morning in Swedish time, before the day-ahead bids close at 12:00.
resource "google_cloud_scheduler_job" "daily" {
  name      = "${var.name}-daily"
  region    = var.scheduler_region
  schedule  = var.job_schedule
  time_zone = "Europe/Stockholm"
  paused    = var.schedule_paused

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.job.name}:run"
    oauth_token {
      service_account_email = google_service_account.scheduler.email
    }
  }
  depends_on = [google_cloud_run_v2_job_iam_member.scheduler_runs_job]
}
