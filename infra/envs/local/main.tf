# Emulator root. The same lake module as envs/aws: buckets, Glue catalog, workgroup.
#
# Lake Formation, Cognito and AgentCore are not applied here. Locally the agent and the
# MCP server run under Docker Compose, tokens come from a development key pair, and the
# governed query path is the enforcement layer.

locals {
  policy = yamldecode(file("${path.module}/../../../governance/policy.yaml"))
}

module "lake" {
  source = "../../modules/lake"

  name_prefix   = "ask-the-lake-local"
  account_id    = "000000000000"
  database_name = local.policy.database
  semantic_dir  = "${path.module}/../../../semantic"

  # Throwaway environment.
  force_destroy = true
}
