variable "project_id" {
  description = "Google Cloud project to deploy into."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run, the bucket and the image repository."
  type        = string
  default     = "europe-north1"
}

variable "scheduler_region" {
  description = "Cloud Scheduler region. Not every Cloud Run region has Scheduler."
  type        = string
  default     = "europe-west1"
}

variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "elforecast"
}

variable "github_repo" {
  description = "owner/name of the GitHub repository whose main branch may deploy. Leave empty to deploy only with scripts/deploy-gcp.sh."
  type        = string
  default     = ""
}

variable "job_schedule" {
  description = "When the daily job runs, as cron in Swedish time. 10:15 is after the grid operator's load forecast is due at 10:00 and before the day-ahead bids close at 12:00."
  type        = string
  default     = "15 10 * * *"
}

variable "api_min_instances" {
  description = "0 lets the web service stop when nobody visits, which is free but makes the first visit slow. 1 keeps it running."
  type        = number
  default     = 0
}

variable "schedule_paused" {
  description = "The live service runs on Azure since 1 January 2027, so the daily job here is paused. Two clouds running it would each keep their own record. Set to false only after pausing the Azure job."
  type        = bool
  default     = true
}
