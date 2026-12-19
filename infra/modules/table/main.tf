terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "table_name" { type = string }
variable "replica_region" { type = string }
variable "primary_region" { type = string }
variable "secondary_region" { type = string }
variable "retention_days" { type = number }

# Global table: events replicate between the two regions. Control data (fault flags, sentinel,
# conflict records) lives in a regional table created by each regional_app module, so a lab fault never replicates.
resource "aws_dynamodb_table" "events" {
  name             = var.table_name
  billing_mode     = "PAY_PER_REQUEST"
  hash_key         = "pk"
  range_key        = "sk"
  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  attribute {
    name = "gsi1pk"
    type = "S"
  }
  attribute {
    name = "gsi1sk"
    type = "S"
  }

  global_secondary_index {
    name            = "kind-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }

  replica {
    region_name            = var.replica_region
    point_in_time_recovery = true
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  deletion_protection_enabled = true

  lifecycle {
    prevent_destroy = true
  }
}

output "table_arn" { value = aws_dynamodb_table.events.arn }
output "replica_arn" {
  value = replace(aws_dynamodb_table.events.arn, ":${var.primary_region}:", ":${var.replica_region}:")
}
