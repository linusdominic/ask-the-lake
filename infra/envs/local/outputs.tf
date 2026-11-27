output "database_name" {
  description = "Glue database."
  value       = module.lake.database_name
}

output "table_names" {
  description = "Glue tables."
  value       = module.lake.table_names
}

output "workgroup_name" {
  description = "Athena workgroup."
  value       = module.lake.workgroup_name
}

output "lake_bucket" {
  description = "Bucket the seed step uploads Parquet to."
  value       = module.lake.lake_bucket
}

output "lake_prefix" {
  description = "Key prefix of the table folders."
  value       = module.lake.lake_prefix
}

output "results_bucket" {
  description = "Athena query results."
  value       = module.lake.results_bucket
}

output "audit_bucket" {
  description = "Audit records."
  value       = module.lake.audit_bucket
}
