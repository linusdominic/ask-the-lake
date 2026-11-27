variable "name_prefix" {
  description = "Prefix for resource names. Hyphens are replaced where a service does not allow them."
  type        = string
}

variable "account_id" {
  description = "Account the runtimes run in."
  type        = string
}

variable "image_tag" {
  description = "Tag of the container image in the ECR repository this module creates."
  type        = string
}

variable "bedrock_model_id" {
  description = "Model or inference profile id the agent calls."
  type        = string
}

variable "bedrock_model_arns" {
  description = "ARNs the runtime role may invoke: the inference profile and the foundation models behind it."
  type        = list(string)
}

variable "workgroup_name" {
  description = "Athena workgroup every query runs in."
  type        = string
}

variable "audit_bucket" {
  description = "Bucket for audit records."
  type        = string
}

variable "audit_bucket_arn" {
  description = "ARN of the audit bucket."
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key that encrypts the audit bucket."
  type        = string
}

variable "query_role_arn_template" {
  description = "Query role ARN with {group} in place of the data group name."
  type        = string
}

variable "jwt_issuer" {
  description = "Token issuer."
  type        = string
}

variable "jwt_discovery_url" {
  description = "OpenID Connect discovery document of the issuer."
  type        = string
}

variable "jwt_jwks_url" {
  description = "Signing keys of the issuer."
  type        = string
}

variable "jwt_client_id" {
  description = "App client whose tokens are accepted."
  type        = string
}

variable "jwt_groups_claim" {
  description = "Claim that carries the caller's groups."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
