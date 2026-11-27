output "ecr_repository_url" {
  description = "Push the image here before applying with a new image_tag."
  value       = aws_ecr_repository.this.repository_url
}

output "runtime_role_arn" {
  description = "Role both runtimes run as. The query roles trust it."
  value       = aws_iam_role.runtime.arn
}

output "agent_runtime_arn" {
  description = "The agent runtime."
  value       = aws_bedrockagentcore_agent_runtime.agent.agent_runtime_arn
}

output "mcp_runtime_arn" {
  description = "The MCP runtime."
  value       = aws_bedrockagentcore_agent_runtime.mcp.agent_runtime_arn
}

output "gateway_url" {
  description = "MCP endpoint for other agents and BI tools."
  value       = aws_bedrockagentcore_gateway.this.gateway_url
}
