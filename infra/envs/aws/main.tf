# The production environment. The lake module is the one the local stack applies. The
# other three modules add what only AWS has: Lake Formation enforcement, the staff user
# pool, and the AgentCore runtimes and gateway.

locals {
  name_prefix   = "ask-the-lake-${var.environment}"
  policy_file   = "${path.module}/../../../governance/policy.yaml"
  semantic_dir  = "${path.module}/../../../semantic"
  policy        = yamldecode(file(local.policy_file))
  runtime_roles = [module.agent.runtime_role_arn]
}

data "aws_iam_policy_document" "data_key" {
  statement {
    sid       = "AccountAdministersTheKey"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.aws_account_id}:root"]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "ask-the-lake ${var.environment}: lake, query results, audit records, image"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.data_key.json
}

resource "aws_kms_alias" "data" {
  name          = "alias/${local.name_prefix}"
  target_key_id = aws_kms_key.data.key_id
}

module "lake" {
  source = "../../modules/lake"

  name_prefix   = local.name_prefix
  account_id    = var.aws_account_id
  bucket_suffix = var.aws_account_id
  database_name = local.policy.database
  semantic_dir  = local.semantic_dir
  kms_key_arn   = aws_kms_key.data.arn

  bytes_scanned_cutoff_per_query = var.bytes_scanned_cutoff_per_query
  audit_retention_days           = var.audit_retention_days
}

module "identity" {
  source = "../../modules/identity"

  name_prefix = local.name_prefix
  policy_file = local.policy_file
}

module "governance" {
  source = "../../modules/governance"

  name_prefix        = local.name_prefix
  account_id         = var.aws_account_id
  policy_file        = local.policy_file
  database_name      = module.lake.database_name
  table_names        = module.lake.table_names
  lake_bucket_arn    = module.lake.lake_bucket_arn
  lake_prefix        = module.lake.lake_prefix
  results_bucket_arn = module.lake.results_bucket_arn
  workgroup_arn      = module.lake.workgroup_arn
  kms_key_arn        = aws_kms_key.data.arn
  lake_admin_arns    = var.lake_admin_arns
  agent_role_arns    = local.runtime_roles
}

module "agent" {
  source = "../../modules/agent"

  name_prefix        = local.name_prefix
  account_id         = var.aws_account_id
  image_tag          = var.image_tag
  bedrock_model_id   = var.bedrock_model_id
  bedrock_model_arns = var.bedrock_model_arns

  workgroup_name   = module.lake.workgroup_name
  audit_bucket     = module.lake.audit_bucket
  audit_bucket_arn = module.lake.audit_bucket_arn
  kms_key_arn      = aws_kms_key.data.arn

  # Built from names, not from the governance module's outputs, so the runtime role
  # and the query roles that trust it do not depend on each other.
  query_role_arn_template = "arn:aws:iam::${var.aws_account_id}:role/${local.name_prefix}-query-{group}"

  jwt_issuer        = module.identity.issuer
  jwt_discovery_url = module.identity.discovery_url
  jwt_jwks_url      = module.identity.jwks_url
  jwt_client_id     = module.identity.client_id
  jwt_groups_claim  = module.identity.groups_claim
}
