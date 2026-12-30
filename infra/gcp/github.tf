# Keyless deploys from GitHub Actions: the workflow proves which repository it runs in and
# receives a short-lived token. No service account key is stored in GitHub. The deployer's
# rights end at this project's image repository, service and job.
locals {
  github = var.github_repo != "" ? 1 : 0
}

resource "google_service_account" "deployer" {
  count        = local.github
  account_id   = "${var.name}-deployer"
  display_name = "GitHub Actions deployer for the electricity forecast"
  depends_on   = [google_project_service.apis]
}

resource "google_artifact_registry_repository_iam_member" "deployer_push" {
  count      = local.github
  repository = google_artifact_registry_repository.app.name
  location   = var.region
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deployer[0].member
}

resource "google_cloud_run_v2_service_iam_member" "deployer_service" {
  count    = local.github
  name     = google_cloud_run_v2_service.api.name
  location = var.region
  role     = "roles/run.developer"
  member   = google_service_account.deployer[0].member
}

resource "google_cloud_run_v2_job_iam_member" "deployer_job" {
  count    = local.github
  name     = google_cloud_run_v2_job.job.name
  location = var.region
  role     = "roles/run.developer"
  member   = google_service_account.deployer[0].member
}

# Needed to deploy a revision that runs as one of the two identities.
resource "google_service_account_iam_member" "deployer_act_as" {
  for_each = local.github == 1 ? {
    api = google_service_account.api.name
    job = google_service_account.job.name
  } : {}
  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deployer[0].member
}

resource "google_iam_workload_identity_pool" "github" {
  count                     = local.github
  workload_identity_pool_id = "${var.name}-github"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  count                              = local.github
  workload_identity_pool_id          = google_iam_workload_identity_pool.github[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "github-actions"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }
  # Only this repository can obtain a token, and only from the main branch.
  attribute_condition = "assertion.repository == \"${var.github_repo}\" && assertion.ref == \"refs/heads/main\""
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "github_impersonate" {
  count              = local.github
  service_account_id = google_service_account.deployer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${var.github_repo}"
}
