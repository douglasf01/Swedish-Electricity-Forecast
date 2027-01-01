variable "subscription_id" {
  description = "Azure subscription to deploy into."
  type        = string
}

variable "location" {
  description = "Azure region. The Azure for Students offer only allows a few, and the list changes. Norway East is the closest of them to Sweden where Container Apps runs. `az policy assignment list` shows the current list."
  type        = string
  default     = "norwayeast"
}

variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "elforecast"
}

variable "image" {
  description = "Container image for the first deployment. Later versions are rolled out by the deploy workflow, so Terraform ignores changes to it."
  type        = string
}

variable "github_repo" {
  description = "owner/name of the GitHub repository whose main branch may deploy."
  type        = string
}

variable "entsoe_token" {
  description = "Security token for the ENTSO-E Transparency Platform, from My Account on transparency.entsoe.eu. It is stored as a secret of the daily job and in the Terraform state, so keep both terraform.tfvars and the state out of git."
  type        = string
  sensitive   = true
}

variable "job_schedule" {
  description = "When the daily job runs, as cron in UTC. 09:15 UTC is 10:15 in winter and 11:15 in summer in Sweden, both before the day-ahead bids close at 12:00."
  type        = string
  default     = "15 9 * * *"
}

variable "api_min_replicas" {
  description = "0 lets the web service stop when nobody visits, which is free but makes the first visit slow. 1 keeps it running."
  type        = number
  default     = 0
}
