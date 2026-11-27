variable "name_prefix" {
  description = "Prefix for the user pool and its client."
  type        = string
}

variable "policy_file" {
  description = "Path to governance/policy.yaml. One user pool group is created per data group."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
