variable "primary_region" {
  type        = string
  description = "First region; must be on the approved list."
  validation {
    condition     = contains(["us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-2"], var.primary_region)
    error_message = "primary_region is not on the approved list."
  }
}

variable "secondary_region" {
  type        = string
  description = "Second region; must differ from the first."
  validation {
    condition     = contains(["us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-2"], var.secondary_region)
    error_message = "secondary_region is not on the approved list."
  }
}

variable "account_id" {
  type        = string
  description = "The only AWS account this configuration may touch."
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "account_id must be 12 digits."
  }
}

variable "public_domain" {
  type        = string
  description = "Status hostname inside an operator-owned hosted zone (the zone is looked up, never created)."
}

variable "hosted_zone_name" {
  type        = string
  description = "Existing operator-owned Route 53 zone, for example example.com."
  default     = ""
}

variable "services" {
  type        = list(string)
  description = "Synthetic service ids from the manifest."
}

variable "budget_usd_max" {
  type        = number
  description = "Monthly budget cap the operator approved. No default on purpose."
  validation {
    condition     = var.budget_usd_max > 0 && var.budget_usd_max <= 50
    error_message = "budget_usd_max must be between 0 and 50 for the lab."
  }
}

variable "budget_alert_email" {
  type        = string
  description = "Where budget alerts go. Use a test inbox you control."
  default     = "alerts@example.com"
}

variable "probe_period_s" {
  type    = number
  default = 60
}

variable "health_check_failure_threshold" {
  type    = number
  default = 2
}

variable "dns_answer_ttl_s" {
  type    = number
  default = 30
}

variable "max_experiment_s" {
  type    = number
  default = 300
}

variable "retention_days" {
  type    = number
  default = 30
}

variable "lambda_package" {
  type        = string
  description = "Path to the built Lambda zip (see infra/README.md). Not committed."
  default     = "../build/regionpulse-lambda.zip"
}

variable "manifest_digest" {
  type        = string
  description = "Digest of the manifest these variables were generated from."
}

variable "tags" {
  type = map(string)
  default = {
    project             = "regionpulse"
    managed-by          = "terraform"
    data-classification = "synthetic"
  }
}
