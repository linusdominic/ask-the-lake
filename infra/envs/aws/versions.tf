terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }

  # Remote state. Create the bucket out of band (versioned, encrypted, public access
  # blocked), then fill in the names and run `terraform init`. use_lockfile keeps the
  # lock next to the state object, so no DynamoDB table is needed.
  #
  # backend "s3" {
  #   bucket       = "<org>-terraform-state-<account-id>"
  #   key          = "ask-the-lake/<environment>/terraform.tfstate"
  #   region       = "us-east-1"
  #   encrypt      = true
  #   use_lockfile = true
  # }
}
