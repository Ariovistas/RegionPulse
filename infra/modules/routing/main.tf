terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "hosted_zone_name" { type = string }
variable "record_name" { type = string }
variable "failure_threshold" { type = number }
variable "ttl" { type = number }
variable "endpoints" {
  type        = map(string)
  description = "region => API hostname"
}

# The hosted zone is operator-owned and only looked up. This configuration never creates or deletes a zone.
data "aws_route53_zone" "operator" {
  name         = var.hosted_zone_name
  private_zone = false
}

resource "aws_route53_health_check" "ready" {
  for_each          = var.endpoints
  fqdn              = each.value
  port              = 443
  type              = "HTTPS"
  resource_path     = "/ready"
  failure_threshold = var.failure_threshold
  request_interval  = 30
  tags = {
    Name = "regionpulse-ready-${each.key}"
  }
}

resource "aws_route53_record" "latency" {
  for_each        = var.endpoints
  zone_id         = data.aws_route53_zone.operator.zone_id
  name            = var.record_name
  type            = "CNAME"
  ttl             = var.ttl
  records         = [each.value]
  set_identifier  = each.key
  health_check_id = aws_route53_health_check.ready[each.key].id
  latency_routing_policy {
    region = each.key
  }
}

output "health_check_ids" { value = { for k, v in aws_route53_health_check.ready : k => v.id } }
output "record_fqdn" { value = var.record_name }
