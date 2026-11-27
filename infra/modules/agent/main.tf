# The agent and the MCP server on Amazon Bedrock AgentCore.
#
# One container image, two runtimes:
#   agent  HTTP protocol. Staff ask questions here.
#   mcp    MCP protocol. The same five tools for other agents and BI tools, published
#          through an AgentCore Gateway.
#
# Both runtimes and the gateway accept only tokens from the staff user pool, and both
# runtimes hand the token to the code, which verifies it again and takes the caller's
# groups from it. The gateway passes the caller's token through to the MCP runtime, so
# a tool call made by another agent is still governed as the person behind it.

data "aws_region" "current" {}

locals {
  region = data.aws_region.current.region

  # AgentCore names allow letters, digits and underscores.
  runtime_name = replace(var.name_prefix, "-", "_")

  image_uri = "${aws_ecr_repository.this.repository_url}:${var.image_tag}"

  query_role_arn_pattern = replace(var.query_role_arn_template, "{group}", "*")

  common_environment = {
    LAKE_WORKGROUP               = var.workgroup_name
    LAKE_AUDIT_BUCKET            = var.audit_bucket
    LAKE_JWT_ISSUER              = var.jwt_issuer
    LAKE_JWT_AUDIENCE            = var.jwt_client_id
    LAKE_JWT_JWKS_URL            = var.jwt_jwks_url
    LAKE_JWT_GROUPS_CLAIM        = var.jwt_groups_claim
    LAKE_QUERY_ROLE_ARN_TEMPLATE = var.query_role_arn_template
  }

  mcp_runtime_url = join("", [
    "https://bedrock-agentcore.${local.region}.amazonaws.com/runtimes/",
    urlencode(aws_bedrockagentcore_agent_runtime.mcp.agent_runtime_arn),
    "/invocations?qualifier=${aws_bedrockagentcore_agent_runtime_endpoint.mcp.name}",
  ])
}

# --- image ------------------------------------------------------------------------

resource "aws_ecr_repository" "this" {
  name                 = var.name_prefix
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = var.kms_key_arn
  }

  tags = var.tags
}

# --- the role both runtimes run as -------------------------------------------------

data "aws_iam_policy_document" "runtime_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:bedrock-agentcore:${local.region}:${var.account_id}:*"]
    }
  }
}

data "aws_iam_policy_document" "runtime" {
  # The runtime role cannot read the lake and cannot call Athena. It can only become a
  # group's query role, and Lake Formation decides what that role sees.
  statement {
    sid       = "BecomeTheCallersQueryRole"
    actions   = ["sts:AssumeRole"]
    resources = [local.query_role_arn_pattern]
  }

  statement {
    sid       = "WriteAuditRecords"
    actions   = ["s3:PutObject"]
    resources = ["${var.audit_bucket_arn}/audit/*"]
  }

  statement {
    sid       = "EncryptAuditRecords"
    actions   = ["kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }

  statement {
    sid       = "InvokeTheModel"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = var.bedrock_model_arns
  }

  statement {
    sid       = "PullTheImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.this.arn]
  }

  statement {
    sid       = "AuthenticateToEcr"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "WriteLogs"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = ["arn:aws:logs:${local.region}:${var.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"]
  }

  statement {
    sid = "WriteTraces"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role" "runtime" {
  name               = "${var.name_prefix}-runtime"
  assume_role_policy = data.aws_iam_policy_document.runtime_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "runtime" {
  name   = "governed-agent"
  role   = aws_iam_role.runtime.id
  policy = data.aws_iam_policy_document.runtime.json
}

# --- the agent ----------------------------------------------------------------------

resource "aws_bedrockagentcore_agent_runtime" "agent" {
  agent_runtime_name = "${local.runtime_name}_agent"
  description        = "Answers staff questions about the lake. SQL goes through the governed query path."
  role_arn           = aws_iam_role.runtime.arn

  agent_runtime_artifact {
    container_configuration {
      container_uri = local.image_uri
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = var.jwt_discovery_url
      allowed_clients = [var.jwt_client_id]
    }
  }

  # The code reads the caller's groups from the token, so the token must reach it.
  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }

  environment_variables = merge(local.common_environment, {
    LAKE_SERVE            = "agent"
    LAKE_MODEL            = "bedrock"
    LAKE_BEDROCK_MODEL_ID = var.bedrock_model_id
  })

  tags = var.tags

  depends_on = [aws_iam_role_policy.runtime]
}

resource "aws_bedrockagentcore_agent_runtime_endpoint" "agent" {
  name             = "live"
  agent_runtime_id = aws_bedrockagentcore_agent_runtime.agent.agent_runtime_id
  description      = "The version staff talk to. Move it only after the evaluation passes."
  tags             = var.tags
}

# --- the MCP server -----------------------------------------------------------------

resource "aws_bedrockagentcore_agent_runtime" "mcp" {
  agent_runtime_name = "${local.runtime_name}_mcp"
  description        = "The lake's tools as an MCP server. No model runs here."
  role_arn           = aws_iam_role.runtime.arn

  agent_runtime_artifact {
    container_configuration {
      container_uri = local.image_uri
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "MCP"
  }

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = var.jwt_discovery_url
      allowed_clients = [var.jwt_client_id]
    }
  }

  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }

  environment_variables = merge(local.common_environment, {
    LAKE_SERVE = "mcp"
    # The MCP server never calls a model. The setting only has to be valid.
    LAKE_MODEL = "scripted"
  })

  tags = var.tags

  depends_on = [aws_iam_role_policy.runtime]
}

resource "aws_bedrockagentcore_agent_runtime_endpoint" "mcp" {
  name             = "live"
  agent_runtime_id = aws_bedrockagentcore_agent_runtime.mcp.agent_runtime_id
  description      = "The version the gateway routes to."
  tags             = var.tags
}

# --- the gateway other agents and BI tools connect to --------------------------------

data "aws_iam_policy_document" "gateway_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }
  }
}

data "aws_iam_policy_document" "gateway" {
  statement {
    sid       = "InvokeTheMcpRuntime"
    actions   = ["bedrock-agentcore:InvokeAgentRuntime"]
    resources = [aws_bedrockagentcore_agent_runtime.mcp.agent_runtime_arn, "${aws_bedrockagentcore_agent_runtime.mcp.agent_runtime_arn}/*"]
  }
}

resource "aws_iam_role" "gateway" {
  name               = "${var.name_prefix}-gateway"
  assume_role_policy = data.aws_iam_policy_document.gateway_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "gateway" {
  name   = "invoke-mcp-runtime"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.gateway.json
}

resource "aws_bedrockagentcore_gateway" "this" {
  name            = "${var.name_prefix}-tools"
  description     = "Governed access to the lake for agents and BI tools."
  role_arn        = aws_iam_role.gateway.arn
  protocol_type   = "MCP"
  authorizer_type = "CUSTOM_JWT"
  kms_key_arn     = var.kms_key_arn

  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = var.jwt_discovery_url
      allowed_clients = [var.jwt_client_id]
    }
  }

  tags = var.tags
}

resource "aws_bedrockagentcore_gateway_target" "lake_tools" {
  name               = "lake-tools"
  description        = "list_tables, describe_table, list_metrics, get_metric, run_query."
  gateway_identifier = aws_bedrockagentcore_gateway.this.gateway_id

  target_configuration {
    mcp {
      mcp_server {
        endpoint = local.mcp_runtime_url
      }
    }
  }

  # The caller's own token goes to the MCP server. The gateway does not swap it for a
  # service identity, because the tools are governed per person.
  credential_provider_configuration {
    jwt_passthrough {}
  }

  depends_on = [aws_iam_role_policy.gateway]
}
