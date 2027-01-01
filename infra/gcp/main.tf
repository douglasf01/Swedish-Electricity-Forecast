# The daily routine on a SQLite file, on Google Cloud: a Cloud Run job that Cloud Scheduler
# starts, a Cloud Run service for the web page that scales to zero, a Cloud Storage bucket for
# the database, the models and state.json, and Secret Manager for the one secret. Not in use:
# the live service runs on Azure and the schedule here is paused (schedule_paused).
#
#   cp terraform.tfvars.example terraform.tfvars     # fill in the two values
#   terraform init
#   terraform apply -target=google_secret_manager_secret.entsoe_token
#   printf '%s' "$ENTSO" | gcloud secrets versions add elforecast-entsoe-token --data-file=-
#   terraform apply
#   ../../scripts/deploy-gcp.sh your-project-id      # build, push and roll out the image
#
# The job needs the token to exist before it can be created, hence the two applies. The value
# is added by hand so that it never enters the Terraform state.
terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0"
    }
  }
}

provider "google" {
  project               = var.project_id
  region                = var.region
  billing_project       = var.project_id
  user_project_override = true
}

locals {
  apis = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudscheduler.googleapis.com",
    "storage.googleapis.com",
    "secretmanager.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
    "logging.googleapis.com",
    "cloudresourcemanager.googleapis.com",
  ]
  # Placeholder images let Terraform create the service and the job before the first build.
  # After that the image is set by scripts/deploy-gcp.sh or the deploy workflow.
  placeholder_service = "us-docker.pkg.dev/cloudrun/container/hello"
  placeholder_job     = "us-docker.pkg.dev/cloudrun/container/job"
  env = {
    STORAGE    = "gcs"
    GCS_BUCKET = google_storage_bucket.state.name
  }
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "app" {
  repository_id = var.name
  location      = var.region
  format        = "DOCKER"
  description   = "Container images for the electricity forecast"

  # Old images are the main storage cost, so keep the three newest.
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }
  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      older_than = "86400s"
    }
  }
  depends_on = [google_project_service.apis]
}

# Holds the SQLite database, the model files and state.json.
resource "google_storage_bucket" "state" {
  name                        = "${var.project_id}-${var.name}-state"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  # The database holds the record of forecasts and scores, which cannot be made again.
  # Replaced versions are kept for two weeks, so a bad run can be undone.
  versioning {
    enabled = true
  }
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 14
    }
    action {
      type = "Delete"
    }
  }
  depends_on = [google_project_service.apis]
}

# The one secret in the project. Terraform creates it empty and its value is added by hand,
# so the token never enters the Terraform state:
#   printf '%s' "$ENTSO" | gcloud secrets versions add elforecast-entsoe-token --data-file=-
resource "google_secret_manager_secret" "entsoe_token" {
  secret_id = "${var.name}-entsoe-token"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}
