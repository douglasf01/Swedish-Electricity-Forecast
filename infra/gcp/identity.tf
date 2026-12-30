# One identity per part, each with the least it needs. Nothing uses a key or a password.

# The daily job reads and writes the state bucket and reads the ENTSO-E token.
resource "google_service_account" "job" {
  account_id   = "${var.name}-job"
  display_name = "Electricity forecast daily job"
  depends_on   = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "job_writes_state" {
  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectUser"
  member = google_service_account.job.member
}

resource "google_secret_manager_secret_iam_member" "job_reads_token" {
  secret_id = google_secret_manager_secret.entsoe_token.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.job.member
}

# The web service can read state.json and nothing else in the bucket. It never gets the
# token, since it fetches nothing.
resource "google_service_account" "api" {
  account_id   = "${var.name}-api"
  display_name = "Electricity forecast web service"
  depends_on   = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "api_reads_state" {
  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.api.member
  condition {
    title      = "only-state-json"
    expression = "resource.name == \"projects/_/buckets/${google_storage_bucket.state.name}/objects/state.json\""
  }
}

# Cloud Scheduler starts the job as this identity, which may do nothing else.
resource "google_service_account" "scheduler" {
  account_id   = "${var.name}-scheduler"
  display_name = "Triggers the electricity forecast job"
  depends_on   = [google_project_service.apis]
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_runs_job" {
  name     = google_cloud_run_v2_job.job.name
  location = var.region
  role     = "roles/run.invoker"
  member   = google_service_account.scheduler.member
}
