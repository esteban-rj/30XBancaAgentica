variable "aws_account_id" {
  description = "AWS account ID dedicated to the development environment."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "The development AWS account ID must contain exactly 12 digits."
  }
}

variable "aws_managed_endpoint" {
  description = "Use the AWS-managed HTTPS hostname through API Gateway and a private load balancer."
  type        = bool
  default     = false
  nullable    = false
}

variable "public_endpoint" {
  description = "Public development hostname and its issued ACM certificate in us-east-2."
  type = object({
    hostname        = string
    certificate_arn = string
  })
  default = null

  validation {
    condition = var.public_endpoint == null ? true : (
      !var.aws_managed_endpoint &&
      can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.public_endpoint.hostname)) &&
      try(length(var.public_endpoint.hostname) <= 253, false) &&
      can(regex("^arn:aws:acm:us-east-2:${var.aws_account_id}:certificate/[0-9a-f-]{36}$", var.public_endpoint.certificate_arn))
    )
    error_message = "Without the AWS-managed endpoint, supply a lowercase DNS hostname and an ACM certificate ARN in the development account and region."
  }
}

variable "payments_deployment" {
  description = "Published payments image digest and Secrets Manager JSON reference."
  type = object({
    image_digest          = string
    secret_arn            = string
    secret_version_id     = optional(string, "")
    belo_client_id        = optional(string)
    belo_owner_secret_arn = optional(string)
  })
  default = null

  validation {
    condition = var.payments_deployment == null ? true : (
      (var.aws_managed_endpoint || var.public_endpoint != null) &&
      can(regex("^sha256:[0-9a-f]{64}$", var.payments_deployment.image_digest)) &&
      can(regex("^arn:aws:secretsmanager:us-east-2:${var.aws_account_id}:secret:30x-banca-dev-payments-[a-zA-Z0-9/_+=.@-]+$", var.payments_deployment.secret_arn)) &&
      can(regex("^([a-zA-Z0-9_-]{32,64})?$", var.payments_deployment.secret_version_id))
    )
    error_message = "Payments deployment requires a public endpoint, an image digest and a scoped development secret ARN."
  }

  validation {
    condition = var.payments_deployment == null ? true : (
      var.payments_deployment.belo_client_id == null && var.payments_deployment.belo_owner_secret_arn == null
      ) || (
      try(length(trimspace(var.payments_deployment.belo_client_id)) > 0, false) &&
      can(regex("^arn:aws:secretsmanager:us-east-2:${var.aws_account_id}:secret:30x-banca-dev-belo-user-[a-zA-Z0-9/_+=.@-]+$", var.payments_deployment.belo_owner_secret_arn))
    )
    error_message = "Configure the belo OAuth client ID and a dedicated belo owner secret ARN together."
  }
}

variable "gateway_deployment" {
  description = "Published WhatsApp gateway image, provider settings and Secrets Manager JSON reference."
  type = object({
    image_digest             = string
    secret_arn               = string
    secret_version_id        = optional(string, "")
    whatsapp_phone_number_id = string
    whatsapp_graph_version   = string
    stt_provider             = optional(string, "hermes")
    openai_secret_arn        = optional(string)
    openai_secret_version_id = optional(string)
    tts_provider             = optional(string, "off")
    sol_voice_id             = optional(string)
    hermes_bedrock_model     = optional(string)
    bedrock_model_arns       = optional(set(string), [])
  })
  default = null

  validation {
    condition = var.gateway_deployment == null ? true : (
      var.payments_deployment != null &&
      can(regex("^sha256:[0-9a-f]{64}$", var.gateway_deployment.image_digest)) &&
      can(regex("^arn:aws:secretsmanager:us-east-2:${var.aws_account_id}:secret:30x-banca-dev-gateway-[a-zA-Z0-9/_+=.@-]+$", var.gateway_deployment.secret_arn)) &&
      can(regex("^([a-zA-Z0-9_-]{32,64})?$", var.gateway_deployment.secret_version_id)) &&
      can(regex("^[0-9]+$", var.gateway_deployment.whatsapp_phone_number_id)) &&
      can(regex("^v[0-9]+\\.[0-9]+$", var.gateway_deployment.whatsapp_graph_version)) &&
      contains(["hermes", "sol", "openai"], var.gateway_deployment.stt_provider) &&
      contains(["off", "none", "sol"], var.gateway_deployment.tts_provider)
    )
    error_message = "Gateway deployment requires payments, an image digest, a scoped development secret ARN and valid WhatsApp and voice-provider settings."
  }

  validation {
    condition = var.gateway_deployment == null ? true : (
      var.gateway_deployment.stt_provider == "openai" ? (
        can(regex("^arn:aws:secretsmanager:us-east-2:${var.aws_account_id}:secret:30x-banca-dev-gateway-openai-[a-zA-Z0-9]{6}$", var.gateway_deployment.openai_secret_arn)) &&
        can(regex("^[a-zA-Z0-9_-]{32,64}$", var.gateway_deployment.openai_secret_version_id)) &&
        var.gateway_deployment.openai_secret_arn != var.gateway_deployment.secret_arn
        ) : (
        var.gateway_deployment.openai_secret_arn == null && var.gateway_deployment.openai_secret_version_id == null
      )
    )
    error_message = "OpenAI transcription requires a versioned development OpenAI secret separate from the Meta credentials."
  }

  validation {
    condition = var.gateway_deployment == null ? true : (
      (var.gateway_deployment.hermes_bedrock_model == null) == (length(var.gateway_deployment.bedrock_model_arns) == 0) &&
      (var.gateway_deployment.hermes_bedrock_model == null ? true : can(regex("^[a-zA-Z0-9_./:-]+$", var.gateway_deployment.hermes_bedrock_model))) &&
      alltrue([
        for arn in var.gateway_deployment.bedrock_model_arns :
        can(regex("^arn:aws:bedrock:([a-z0-9-]+::foundation-model|us-east-2:${var.aws_account_id}:inference-profile)/[a-zA-Z0-9_.:-]+$", arn))
      ])
    )
    error_message = "Configure the Hermes Bedrock model and explicit model or inference-profile ARNs together."
  }
}
