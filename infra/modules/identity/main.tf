# Who is asking: a Cognito user pool whose groups are the data groups of the policy file.
#
# A signed-in user's token carries the cognito:groups claim. AgentCore Runtime and
# Gateway check the token against this pool before a request reaches the code, and the
# code checks it again and maps the claim to exactly one data group.

data "aws_region" "current" {}

locals {
  policy = yamldecode(file(var.policy_file))
  issuer = "https://cognito-idp.${data.aws_region.current.region}.amazonaws.com/${aws_cognito_user_pool.this.id}"
}

resource "aws_cognito_user_pool" "this" {
  name = var.name_prefix

  # Staff accounts are created by an administrator or federated from the corporate
  # directory. Nobody signs themselves up for access to the lake.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  mfa_configuration = "ON"

  software_token_mfa_configuration {
    enabled = true
  }

  password_policy {
    minimum_length    = 14
    require_lowercase = true
    require_uppercase = true
    require_numbers   = true
    require_symbols   = true
  }

  deletion_protection = "ACTIVE"
  tags                = var.tags
}

resource "aws_cognito_user_group" "data_group" {
  for_each = local.policy.groups

  name         = each.key
  description  = try(each.value.description, null)
  user_pool_id = aws_cognito_user_pool.this.id
}

resource "aws_cognito_user_pool_client" "staff" {
  name         = "${var.name_prefix}-staff"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret               = false
  explicit_auth_flows           = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  access_token_validity  = 15
  id_token_validity      = 15
  refresh_token_validity = 8

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "hours"
  }
}
