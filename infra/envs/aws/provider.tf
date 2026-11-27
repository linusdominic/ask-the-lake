provider "aws" {
  region = var.region

  # A plan or apply with credentials for any other account stops here.
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project     = "ask-the-lake"
      Environment = var.environment
      ManagedBy   = "terraform"
      Owner       = var.owner
      Repository  = "ask-the-lake"
    }
  }
}
