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
  description = "The GitHub repository whose main branch may deploy, as GitHub names it in its tokens. That is owner/name, or owner@id/name@id for a repository with immutable subjects. `gh api repos/OWNER/NAME/actions/oidc/customization/sub` shows it as sub_claim_prefix, after `repo:`."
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

variable "job_scheduled" {
  description = "true starts the Container Apps job every morning. It is false since the Databricks job took over on 1 January 2027. Set it to true only after pausing that job (`schedule` in databricks.yml), and point the web service back at the state container."
  type        = bool
  default     = false
}

variable "api_min_replicas" {
  description = "0 lets the web service stop when nobody visits, which is free but makes the first visit slow. 1 keeps it running."
  type        = number
  default     = 0
}
