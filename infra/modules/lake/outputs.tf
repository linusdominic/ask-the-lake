output "database_name" {
  description = "Glue database."
  value       = aws_glue_catalog_database.lake.name
}

output "table_names" {
  description = "Glue tables, from the semantic layer."
  value       = sort(keys(aws_glue_catalog_table.this))
}

output "workgroup_name" {
  description = "Athena workgroup."
  value       = aws_athena_workgroup.lake.name
}

output "workgroup_arn" {
  description = "Athena workgroup ARN."
  value       = aws_athena_workgroup.lake.arn
}

output "lake_bucket" {
  description = "Bucket holding the Parquet files."
  value       = aws_s3_bucket.this["lake"].bucket
}

output "lake_bucket_arn" {
  description = "ARN of the lake bucket."
  value       = aws_s3_bucket.this["lake"].arn
}

output "results_bucket" {
  description = "Bucket holding Athena query results."
  value       = aws_s3_bucket.this["results"].bucket
}

output "results_bucket_arn" {
  description = "ARN of the query results bucket."
  value       = aws_s3_bucket.this["results"].arn
}

output "audit_bucket" {
  description = "Bucket holding the audit records."
  value       = aws_s3_bucket.this["audit"].bucket
}

output "audit_bucket_arn" {
  description = "ARN of the audit bucket."
  value       = aws_s3_bucket.this["audit"].arn
}

output "lake_prefix" {
  description = "Key prefix under which each table has its own folder."
  value       = "lake"
}
