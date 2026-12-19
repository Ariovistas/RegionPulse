terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "region" { type = string }
variable "events_table" { type = string }
variable "events_table_arn" { type = string }
variable "lambda_package" { type = string }
variable "probe_period_s" { type = number }
variable "manifest_digest" { type = string }

# Regional control table: fault flags, readiness sentinel, conflict records. Never replicated.
resource "aws_dynamodb_table" "control" {
  name         = "regionpulse-control-${var.region}"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

locals {
  control_table_arn = aws_dynamodb_table.control.arn
}

data "aws_iam_policy_document" "assume_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# Least privilege: the public API can only read; the writer can only create items (conditional puts).
data "aws_iam_policy_document" "api_read" {
  statement {
    sid       = "ReadEvents"
    actions   = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:DescribeTable"]
    resources = [var.events_table_arn, "${var.events_table_arn}/index/kind-index", local.control_table_arn]
  }
}

data "aws_iam_policy_document" "writer" {
  statement {
    sid       = "CreateEvents"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"]
    resources = [var.events_table_arn, local.control_table_arn]
  }
}

resource "aws_iam_role" "api" {
  name               = "regionpulse-api-${var.region}"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

resource "aws_iam_role_policy" "api" {
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api_read.json
}

resource "aws_iam_role" "writer" {
  name               = "regionpulse-writer-${var.region}"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

resource "aws_iam_role_policy" "writer" {
  role   = aws_iam_role.writer.id
  policy = data.aws_iam_policy_document.writer.json
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/regionpulse-api-${var.region}"
  retention_in_days = 14
}

resource "aws_lambda_function" "api" {
  function_name                  = "regionpulse-api-${var.region}"
  role                           = aws_iam_role.api.arn
  handler                        = "regionpulse_lambda.public_api"
  runtime                        = "python3.12"
  filename                       = var.lambda_package
  source_code_hash               = filebase64sha256(var.lambda_package)
  timeout                        = 5
  memory_size                    = 256
  reserved_concurrent_executions = 20
  environment {
    variables = {
      REGIONPULSE_REGION       = var.region
      REGIONPULSE_EVENTS_TABLE = var.events_table
      REGIONPULSE_MANIFEST_SHA = var.manifest_digest
    }
  }
  depends_on = [aws_cloudwatch_log_group.api]
}

resource "aws_lambda_function" "writer" {
  function_name                  = "regionpulse-writer-${var.region}"
  role                           = aws_iam_role.writer.arn
  handler                        = "regionpulse_lambda.scheduled_writer"
  runtime                        = "python3.12"
  filename                       = var.lambda_package
  source_code_hash               = filebase64sha256(var.lambda_package)
  timeout                        = 20
  memory_size                    = 256
  reserved_concurrent_executions = 2
  environment {
    variables = {
      REGIONPULSE_REGION       = var.region
      REGIONPULSE_EVENTS_TABLE = var.events_table
      REGIONPULSE_MANIFEST_SHA = var.manifest_digest
    }
  }
}

resource "aws_apigatewayv2_api" "public" {
  name          = "regionpulse-${var.region}"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.public.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get" {
  for_each  = toset(["GET /live", "GET /ready", "GET /v1/{proxy+}"])
  api_id    = aws_apigatewayv2_api.public.id
  route_key = each.value
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.public.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 50
    throttling_rate_limit  = 25
  }
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowHttpApi"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.public.execution_arn}/*/*"
}

data "aws_iam_policy_document" "assume_scheduler" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "scheduler_invoke" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.writer.arn]
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "regionpulse-scheduler-${var.region}"
  assume_role_policy = data.aws_iam_policy_document.assume_scheduler.json
}

resource "aws_iam_role_policy" "scheduler" {
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler_invoke.json
}

resource "aws_scheduler_schedule" "writer" {
  name                = "regionpulse-writer-${var.region}"
  schedule_expression = "rate(${var.probe_period_s / 60} minute)"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.writer.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ scheduled_at = "<aws.scheduler.scheduled-time>" })
    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 120
    }
  }
}

output "api_url" { value = aws_apigatewayv2_api.public.api_endpoint }
output "api_domain" { value = replace(aws_apigatewayv2_api.public.api_endpoint, "https://", "") }
