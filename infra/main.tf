locals {
  name          = "regionpulse"
  events_table  = "regionpulse-events"
  manifest_json = jsonencode({ services = var.services, probe_period_s = var.probe_period_s })
}

module "table" {
  source = "./modules/table"
  providers = {
    aws = aws.primary
  }
  table_name       = local.events_table
  replica_region   = var.secondary_region
  retention_days   = var.retention_days
  primary_region   = var.primary_region
  secondary_region = var.secondary_region
}

module "app_primary" {
  source = "./modules/regional_app"
  providers = {
    aws = aws.primary
  }
  region           = var.primary_region
  events_table     = local.events_table
  events_table_arn = module.table.table_arn
  lambda_package   = var.lambda_package
  probe_period_s   = var.probe_period_s
  manifest_digest  = var.manifest_digest
}

module "app_secondary" {
  source = "./modules/regional_app"
  providers = {
    aws = aws.secondary
  }
  region           = var.secondary_region
  events_table     = local.events_table
  events_table_arn = module.table.replica_arn
  lambda_package   = var.lambda_package
  probe_period_s   = var.probe_period_s
  manifest_digest  = var.manifest_digest
}

module "routing" {
  source = "./modules/routing"
  providers = {
    aws = aws.global
  }
  hosted_zone_name  = var.hosted_zone_name
  record_name       = "api.${var.public_domain}"
  failure_threshold = var.health_check_failure_threshold
  ttl               = var.dns_answer_ttl_s
  endpoints = {
    (var.primary_region)   = module.app_primary.api_domain
    (var.secondary_region) = module.app_secondary.api_domain
  }
}

module "static_site" {
  source = "./modules/static_site"
  providers = {
    aws.primary   = aws.primary
    aws.secondary = aws.secondary
    aws.global    = aws.global
  }
  name          = local.name
  public_domain = var.public_domain
  api_origin    = "api.${var.public_domain}"
}

module "observability" {
  source = "./modules/observability"
  providers = {
    aws = aws.global
  }
  budget_usd_max     = var.budget_usd_max
  budget_alert_email = var.budget_alert_email
  health_check_ids   = module.routing.health_check_ids
}
