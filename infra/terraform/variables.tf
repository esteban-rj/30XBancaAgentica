variable "aws_account_id" {
  description = "AWS account ID dedicated to the development environment."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "The development AWS account ID must contain exactly 12 digits."
  }
}
