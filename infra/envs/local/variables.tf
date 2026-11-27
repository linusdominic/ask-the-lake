variable "region" {
  description = "Region name the emulator reports."
  type        = string
  default     = "us-east-1"
}

variable "emulator_endpoint" {
  description = "The emulator, as seen from the Terraform container."
  type        = string
  default     = "http://floci:4566"

  validation {
    condition     = can(regex("^http://(floci|localhost|127\\.0\\.0\\.1):[0-9]{2,5}$", var.emulator_endpoint))
    error_message = "emulator_endpoint must be the compose service (http://floci:<port>) or a loopback address. This root never talks to AWS."
  }
}
