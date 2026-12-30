output "url" {
  description = "Address of the web page."
  value       = google_cloud_run_v2_service.api.uri
}

output "image" {
  description = "Image path to build and push to."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.app.repository_id}/app"
}

output "state_bucket" {
  value = google_storage_bucket.state.name
}

# The three values below go into the repository variables that the deploy workflow reads.
output "GCP_PROJECT" {
  value = var.project_id
}

output "GCP_WORKLOAD_IDENTITY_PROVIDER" {
  value = one(google_iam_workload_identity_pool_provider.github[*].name)
}

output "GCP_SERVICE_ACCOUNT" {
  value = one(google_service_account.deployer[*].email)
}
