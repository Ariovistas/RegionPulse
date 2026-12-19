provider "aws" {
  alias               = "primary"
  region              = var.primary_region
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = var.tags
  }
}

provider "aws" {
  alias               = "secondary"
  region              = var.secondary_region
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = var.tags
  }
}

# CloudFront certificates and Route 53 health checks are global but managed from us-east-1.
provider "aws" {
  alias               = "global"
  region              = "us-east-1"
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = var.tags
  }
}
