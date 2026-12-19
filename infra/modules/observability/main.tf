terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "budget_usd_max" { type = number }
variable "budget_alert_email" { type = string }
variable "health_check_ids" { type = map(string) }

# Budget first: the lab must alert before it can quietly cost money.
resource "aws_budgets_budget" "lab" {
  name         = "regionpulse-lab"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_usd_max)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = ["user:project$regionpulse"]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_alert_email]
  }
}

resource "aws_cloudwatch_metric_alarm" "region_unhealthy" {
  for_each            = var.health_check_ids
  alarm_name          = "regionpulse-region-not-ready-${each.key}"
  alarm_description   = "Runbook: docs/operations.md#region-not-ready"
  namespace           = "AWS/Route53"
  metric_name         = "HealthCheckStatus"
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  dimensions = {
    HealthCheckId = each.value
  }
}
