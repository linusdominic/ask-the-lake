# Lake Formation, generated from governance/policy.yaml.
#
# For every (group, table) in the policy file there is one data cells filter with the
# group's row filter and without the table's restricted columns, granted to that
# group's query role. The governed query path assumes the query role of the caller's
# group before it calls Athena, so the lake applies the same rule the SQL guard
# applied, independently, to whatever statement arrives.
#
# The query roles have no S3 permission on the lake bucket. Athena gets temporary,
# filtered access from Lake Formation (lakeformation:GetDataAccess); nothing that holds
# a query role can read the Parquet files directly.

locals {
  policy = yamldecode(file(var.policy_file))

  groups = {
    for name, group in local.policy.groups : name => {
      tables         = group.tables
      row_filter     = try(group.row_filter, null)
      column_classes = try(group.column_classes, [])
    }
  }

  # table -> column class -> columns
  restricted = {
    for table, spec in local.policy.tables : table => try(spec.restricted_columns, {})
  }

  # One entry per (group, table): the filter that mirrors src/ask_the_lake/governance.py.
  filters = merge([
    for group_name, group in local.groups : {
      for table in group.tables : "${group_name}-${table}" => {
        group      = group_name
        table      = table
        row_filter = group.row_filter
        excluded_columns = sort(flatten([
          for class, columns in local.restricted[table] : columns if !contains(group.column_classes, class)
        ]))
      }
    }
  ]...)
}

# --- the lake is governed by Lake Formation, not by IAM alone ----------------------

resource "aws_lakeformation_data_lake_settings" "this" {
  catalog_id = var.account_id
  admins     = var.lake_admin_arns

  # No create_database_default_permissions or create_table_default_permissions blocks:
  # new databases and tables do not get the IAMAllowedPrincipals grant, so a table is
  # invisible until a Lake Formation permission says otherwise.

  lifecycle {
    precondition {
      condition     = local.policy.database == var.database_name
      error_message = "governance/policy.yaml names a different database than the lake module created."
    }

    precondition {
      condition     = sort(keys(local.policy.tables)) == sort(var.table_names)
      error_message = "governance/policy.yaml and the Glue catalog do not list the same tables."
    }
  }
}

data "aws_iam_policy_document" "lakeformation_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lakeformation.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "lakeformation_data_access" {
  statement {
    sid       = "ReadLakeObjects"
    actions   = ["s3:GetObject"]
    resources = ["${var.lake_bucket_arn}/${var.lake_prefix}/*"]
  }

  statement {
    sid       = "ListLakeBucket"
    actions   = ["s3:ListBucket"]
    resources = [var.lake_bucket_arn]
  }

  statement {
    sid       = "DecryptLakeObjects"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }
}

# The role Lake Formation uses to read the registered location on behalf of queries.
resource "aws_iam_role" "lakeformation_data_access" {
  name               = "${var.name_prefix}-lakeformation-data-access"
  assume_role_policy = data.aws_iam_policy_document.lakeformation_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "lakeformation_data_access" {
  name   = "read-lake"
  role   = aws_iam_role.lakeformation_data_access.id
  policy = data.aws_iam_policy_document.lakeformation_data_access.json
}

resource "aws_lakeformation_resource" "lake" {
  arn      = "${var.lake_bucket_arn}/${var.lake_prefix}"
  role_arn = aws_iam_role.lakeformation_data_access.arn

  # Lake Formation mode only: no hybrid access through IAM.
  hybrid_access_enabled = false

  depends_on = [aws_lakeformation_data_lake_settings.this]
}

# --- one query role per group -------------------------------------------------------

data "aws_iam_policy_document" "query_role_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = var.agent_role_arns
    }
  }
}

data "aws_iam_policy_document" "query_role" {
  statement {
    sid = "RunQueriesInTheWorkgroup"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StopQueryExecution",
      "athena:GetWorkGroup",
    ]
    resources = [var.workgroup_arn]
  }

  statement {
    sid = "ReadTheCatalog"
    actions = [
      "glue:GetDatabase",
      "glue:GetTable",
      "glue:GetTables",
      "glue:GetPartitions",
    ]
    resources = [
      "arn:aws:glue:*:${var.account_id}:catalog",
      "arn:aws:glue:*:${var.account_id}:database/${var.database_name}",
      "arn:aws:glue:*:${var.account_id}:table/${var.database_name}/*",
    ]
  }

  # The only way to the data: credentials vended by Lake Formation, scoped by the
  # role's data cells filters.
  statement {
    sid       = "FilteredDataAccess"
    actions   = ["lakeformation:GetDataAccess"]
    resources = ["*"]
  }

  statement {
    sid = "WriteAndReadQueryResults"
    actions = [
      "s3:GetBucketLocation",
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
    ]
    resources = [var.results_bucket_arn, "${var.results_bucket_arn}/results/*"]
  }

  statement {
    sid       = "EncryptQueryResults"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role" "query" {
  for_each = local.groups

  name                 = "${var.name_prefix}-query-${each.key}"
  description          = "Athena identity for callers in the ${each.key} group. Lake Formation grants it that group's filters only."
  assume_role_policy   = data.aws_iam_policy_document.query_role_assume.json
  max_session_duration = 3600
  tags                 = merge(var.tags, { DataGroup = each.key })
}

resource "aws_iam_role_policy" "query" {
  for_each = aws_iam_role.query

  name   = "governed-athena"
  role   = each.value.id
  policy = data.aws_iam_policy_document.query_role.json
}

# --- filters and grants -------------------------------------------------------------

resource "aws_lakeformation_data_cells_filter" "this" {
  for_each = local.filters

  table_data {
    table_catalog_id = var.account_id
    database_name    = var.database_name
    table_name       = each.value.table
    name             = each.key

    column_wildcard {
      excluded_column_names = each.value.excluded_columns
    }

    row_filter {
      filter_expression = each.value.row_filter

      dynamic "all_rows_wildcard" {
        for_each = each.value.row_filter == null ? [1] : []
        content {}
      }
    }
  }

  depends_on = [aws_lakeformation_resource.lake]
}

resource "aws_lakeformation_permissions" "filter" {
  for_each = local.filters

  principal   = aws_iam_role.query[each.value.group].arn
  permissions = ["SELECT"]

  data_cells_filter {
    table_catalog_id = var.account_id
    database_name    = var.database_name
    table_name       = each.value.table
    name             = aws_lakeformation_data_cells_filter.this[each.key].table_data[0].name
  }
}

resource "aws_lakeformation_permissions" "describe_database" {
  for_each = aws_iam_role.query

  principal   = each.value.arn
  permissions = ["DESCRIBE"]

  database {
    catalog_id = var.account_id
    name       = var.database_name
  }

  depends_on = [aws_lakeformation_data_lake_settings.this]
}
