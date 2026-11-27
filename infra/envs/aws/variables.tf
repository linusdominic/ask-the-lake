variable "aws_account_id" {
  description = "The account this environment lives in. The provider refuses any other."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id is twelve digits."
  }
}

variable "region" {
  description = "Region for every resource."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name, used in resource names and tags."
  type        = string
  default     = "prod"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,9}$", var.environment))
    error_message = "environment is 2 to 10 lower-case letters and digits."
  }
}

variable "owner" {
  description = "Team that owns the environment."
  type        = string
  default     = "data-platform"
}

variable "image_tag" {
  description = "Tag of the image pushed to the ECR repository. Tags are immutable: a new build is a new tag."
  type        = string
}

variable "bedrock_model_id" {
  description = "Model or inference profile id the agent calls."
  type        = string
}

variable "bedrock_model_arns" {
  description = "ARNs the agent may invoke: the inference profile and the foundation models behind it."
  type        = list(string)
}

variable "lake_admin_arns" {
  description = "IAM principals that administer Lake Formation. Include the role that runs Terraform."
  type        = list(string)
}

variable "bytes_scanned_cutoff_per_query" {
  description = "Athena cancels a query that scans more than this many bytes."
  type        = number
  default     = 1073741824
}

variable "audit_retention_days" {
  description = "How long an audit record cannot be changed or deleted."
  type        = number
  default     = 400
}
