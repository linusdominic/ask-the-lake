variable "name_prefix" {
  description = "Prefix for bucket and workgroup names."
  type        = string
}

variable "account_id" {
  description = "Account that owns the Glue catalog. Set explicitly so the module also works where the provider skips the account lookup."
  type        = string
}

variable "database_name" {
  description = "Glue database name. Must be the database in governance/policy.yaml."
  type        = string
}

variable "semantic_dir" {
  description = "Directory with the semantic layer files. Their column lists become the Glue tables."
  type        = string
}

variable "bucket_suffix" {
  description = "Appended to bucket names to make them globally unique, for example the account id."
  type        = string
  default     = ""
}

variable "kms_key_arn" {
  description = "KMS key for the buckets and the query results. Null uses SSE-S3."
  type        = string
  default     = null
}

variable "bytes_scanned_cutoff_per_query" {
  description = "Athena cancels a query that scans more than this many bytes."
  type        = number
  default     = 1073741824

  validation {
    condition     = var.bytes_scanned_cutoff_per_query >= 10485760
    error_message = "Athena's minimum cutoff is 10 MB (10485760 bytes)."
  }
}

variable "result_retention_days" {
  description = "Query result files are deleted after this many days."
  type        = number
  default     = 7
}

variable "audit_retention_days" {
  description = "Object Lock retention for audit records, in days. Null turns Object Lock off."
  type        = number
  default     = null
}

variable "force_destroy" {
  description = "Allow terraform destroy to delete non-empty buckets and the workgroup. For throwaway environments only."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
