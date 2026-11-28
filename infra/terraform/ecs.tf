locals {
  hosted        = var.payments_deployment != null && (var.aws_managed_endpoint || var.public_endpoint != null)
  managed_https = local.hosted && var.aws_managed_endpoint
  public_url = !local.hosted ? null : (
    local.managed_https ? one(aws_apigatewayv2_api.public[*].api_endpoint) : "https://${var.public_endpoint.hostname}"
  )
  public_hostname = local.public_url == null ? null : trimsuffix(trimprefix(local.public_url, "https://"), "/")
  deployments = {
    for application, deployment in {
      payments = var.payments_deployment
      gateway  = var.gateway_deployment
    } : application => deployment if local.hosted && deployment != null
  }
  ports = {
    payments = 8080
    gateway  = 8081
  }
  task_roles = {
    payments = "payments"
    gateway  = "hermes"
  }
  belo_owner_secret_arn = try(var.payments_deployment.belo_owner_secret_arn, null)
  resources = {
    payments = { cpu = "256", memory = "512" }
    gateway  = { cpu = "512", memory = "1024" }
  }
  environment = {
    payments = {
      BANK_HOSTED            = "1"
      BANK_PUBLIC_URL        = local.public_url
      BANK_TABLE             = aws_dynamodb_table.payments.name
      BANK_TRUST_API_GATEWAY = local.managed_https ? "1" : null
      BELO_CLIENT_ID         = try(var.payments_deployment.belo_client_id, null)
      BELO_OWNER_SECRET_ARN  = one(data.aws_secretsmanager_secret.belo_owner[*].arn)
    }
    gateway = {
      BANK_API_URL                   = local.public_url
      BANK_PUBLIC_URL                = local.public_url
      GATEWAY_BEDROCK_MODEL          = try(var.gateway_deployment.hermes_bedrock_model, null)
      GATEWAY_HOST                   = "0.0.0.0"
      GATEWAY_PORT                   = tostring(local.ports.gateway)
      GATEWAY_STT_PROVIDER           = try(var.gateway_deployment.stt_provider, null)
      GATEWAY_TABLE                  = aws_dynamodb_table.gateway.name
      GATEWAY_TTS_PROVIDER           = try(var.gateway_deployment.tts_provider == "none" ? "off" : var.gateway_deployment.tts_provider, null)
      HERMES_BEDROCK_MODEL           = try(var.gateway_deployment.hermes_bedrock_model, null)
      SOL_VOICE_ID                   = try(var.gateway_deployment.sol_voice_id, null)
      WHATSAPP_CLOUD_PHONE_NUMBER_ID = try(var.gateway_deployment.whatsapp_phone_number_id, null)
      WHATSAPP_GRAPH_VERSION         = try(var.gateway_deployment.whatsapp_graph_version, null)
    }
  }
  uses_sol    = try(var.gateway_deployment.stt_provider == "sol" || var.gateway_deployment.tts_provider == "sol", false)
  uses_openai = try(local.deployments.gateway.stt_provider == "openai", false)
  secret_keys = {
    payments = ["BANK_OWNER_SECRET", "BANK_SERVICE_TOKEN"]
    gateway = concat([
      "WHATSAPP_CLOUD_ACCESS_TOKEN",
      "WHATSAPP_CLOUD_APP_SECRET",
      "WHATSAPP_CLOUD_VERIFY_TOKEN",
    ], local.uses_sol ? ["SOL_API_KEY"] : [])
  }
  secret_references = {
    for application, deployment in local.deployments : application => {
      for key in local.secret_keys[application] :
      key => "${data.aws_secretsmanager_secret.runtime[application].arn}:${key}::${deployment.secret_version_id}"
    }
  }
}

data "aws_secretsmanager_secret" "runtime" {
  for_each = merge(
    { for application, deployment in local.deployments : application => deployment.secret_arn },
    local.uses_openai ? { gateway_openai = var.gateway_deployment.openai_secret_arn } : {},
  )

  arn = each.value

  lifecycle {
    postcondition {
      condition     = self.kms_key_id == null || self.kms_key_id == "" || self.kms_key_id == "alias/aws/secretsmanager"
      error_message = "Use the default Secrets Manager encryption key for development task secrets."
    }
  }
}

data "aws_secretsmanager_secret" "belo_owner" {
  count = local.hosted && local.belo_owner_secret_arn != null ? 1 : 0

  arn = local.belo_owner_secret_arn

  lifecycle {
    postcondition {
      condition     = self.kms_key_id == null || self.kms_key_id == "" || self.kms_key_id == "alias/aws/secretsmanager"
      error_message = "Use the default Secrets Manager encryption key for the belo development owner secret."
    }
  }
}

resource "aws_ecs_task_definition" "app" {
  for_each = local.deployments

  family                   = "${local.name_prefix}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = local.resources[each.key].cpu
  memory                   = local.resources[each.key].memory
  execution_role_arn       = aws_iam_role.task["execution"].arn
  task_role_arn            = aws_iam_role.task[local.task_roles[each.key]].arn
  skip_destroy             = true

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name      = each.key
    image     = "${aws_ecr_repository.app[each.key].repository_url}@${each.value.image_digest}"
    essential = true
    portMappings = [{
      containerPort = local.ports[each.key]
      protocol      = "tcp"
    }]
    linuxParameters = { initProcessEnabled = true }
    environment = [
      for name, value in local.environment[each.key] : { name = name, value = value } if value != null
    ]
    secrets = [
      for name, reference in merge(
        local.secret_references[each.key],
        each.key == "gateway" ? { BANK_SERVICE_TOKEN = local.secret_references.payments.BANK_SERVICE_TOKEN } : {},
        each.key == "gateway" && local.uses_openai ? {
          OPENAI_TRANSCRIPTION_API_KEY = "${data.aws_secretsmanager_secret.runtime["gateway_openai"].arn}:OPENAI_TRANSCRIPTION_API_KEY::${var.gateway_deployment.openai_secret_version_id}"
        } : {},
      ) : { name = name, valueFrom = reference }
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.app[local.task_roles[each.key]].name
        awslogs-region        = local.aws_region
        awslogs-stream-prefix = each.key
      }
    }
  }])

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_ecs_service" "app" {
  for_each = local.deployments

  name                              = "${local.name_prefix}-${each.key}"
  cluster                           = aws_ecs_cluster.app.arn
  task_definition                   = aws_ecs_task_definition.app[each.key].arn
  launch_type                       = "FARGATE"
  platform_version                  = "1.4.0"
  desired_count                     = 1
  health_check_grace_period_seconds = 60
  wait_for_steady_state             = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = [for subnet in aws_subnet.public : subnet.id]
    security_groups  = [aws_security_group.task[each.key].id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.app[each.key].arn
    container_name   = each.key
    container_port   = local.ports[each.key]
  }

  timeouts {
    create = "12m"
    update = "12m"
  }

  depends_on = [
    aws_ecs_cluster_capacity_providers.app,
    aws_iam_role_policy.execution,
    aws_iam_role_policy.execution_secrets,
    aws_iam_role_policy.payments,
    aws_iam_role_policy.belo_owner,
    aws_iam_role_policy.gateway,
    aws_iam_role_policy.bedrock,
    aws_apigatewayv2_stage.public,
    aws_lb_listener_rule.gateway,
    aws_lb_listener_rule.payments,
    aws_vpc_security_group_egress_rule.load_balancer_to_task,
    aws_vpc_security_group_egress_rule.task_https,
    aws_vpc_security_group_ingress_rule.load_balancer_to_task,
  ]
}
