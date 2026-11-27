output "ecr_repository_url" {
  description = "Push the image here, then apply with its tag."
  value       = module.agent.ecr_repository_url
}

output "agent_runtime_arn" {
  description = "The agent. Invoke it with a token from the staff user pool."
  value       = module.agent.agent_runtime_arn
}

output "gateway_url" {
  description = "MCP endpoint for other agents and BI tools."
  value       = module.agent.gateway_url
}

output "user_pool_id" {
  description = "Staff user pool. Its groups are the data groups of governance/policy.yaml."
  value       = module.identity.user_pool_id
}

output "user_pool_client_id" {
  description = "App client staff sign in with."
  value       = module.identity.client_id
}

output "lake_bucket" {
  description = "Where the Parquet files go: s3://<bucket>/lake/<table>/."
  value       = module.lake.lake_bucket
}

output "audit_bucket" {
  description = "Audit records, under Object Lock."
  value       = module.lake.audit_bucket
}

output "workgroup_name" {
  description = "Athena workgroup."
  value       = module.lake.workgroup_name
}

output "data_cells_filters" {
  description = "The Lake Formation filters generated from the policy file."
  value       = module.governance.data_cells_filters
}

output "query_role_arns" {
  description = "Athena identity per data group."
  value       = module.governance.query_role_arns
}
