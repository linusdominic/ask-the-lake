output "user_pool_id" {
  description = "Cognito user pool."
  value       = aws_cognito_user_pool.this.id
}

output "client_id" {
  description = "App client staff sign in with. Tokens for any other client are refused."
  value       = aws_cognito_user_pool_client.staff.id
}

output "issuer" {
  description = "Token issuer (the iss claim)."
  value       = local.issuer
}

output "discovery_url" {
  description = "OpenID Connect discovery document, for the AgentCore JWT authorizers."
  value       = "${local.issuer}/.well-known/openid-configuration"
}

output "jwks_url" {
  description = "Signing keys, for the code's own token verification."
  value       = "${local.issuer}/.well-known/jwks.json"
}

output "groups_claim" {
  description = "Claim that carries the caller's groups."
  value       = "cognito:groups"
}
