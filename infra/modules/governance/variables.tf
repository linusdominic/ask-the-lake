variable "name_prefix" {
  description = "Prefix for role names."
  type        = string
}

variable "account_id" {
  description = "Account that owns the Glue catalog."
  type        = string
}

variable "policy_file" {
  description = "Path to governance/policy.yaml. The data cells filters are generated from it."
  type        = string
}

variable "database_name" {
  description = "Glue database the filters apply to. Must equal the database in the policy file."
  type        = string
}

variable "table_names" {
  description = "Glue tables that exist. Must equal the tables in the policy file."
  type        = list(string)
}

variable "lake_bucket_arn" {
  description = "ARN of the bucket registered with Lake Formation."
  type        = string
}

variable "lake_prefix" {
  description = "Key prefix of the table folders in the lake bucket."
  type        = string
}

variable "results_bucket_arn" {
  description = "ARN of the Athena query results bucket."
  type        = string
}

variable "workgroup_arn" {
  description = "ARN of the Athena workgroup the query roles may use."
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key that encrypts the lake and the query results."
  type        = string
}

variable "lake_admin_arns" {
  description = "IAM principals that administer Lake Formation, for example the deployment role."
  type        = list(string)
}

variable "agent_role_arns" {
  description = "Roles allowed to assume the per-group query roles: the agent and the MCP server."
  type        = list(string)
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
