output "query_role_arns" {
  description = "Query role per data group."
  value       = { for group, role in aws_iam_role.query : group => role.arn }
}

output "query_role_arn_template" {
  description = "Value for LAKE_QUERY_ROLE_ARN_TEMPLATE: the query role ARN with {group} in place of the group name."
  value       = "arn:aws:iam::${var.account_id}:role/${var.name_prefix}-query-{group}"
}

output "data_cells_filters" {
  description = "The generated filters: name, table, row filter and excluded columns."
  value       = local.filters
}
