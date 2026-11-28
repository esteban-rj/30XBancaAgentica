resource "aws_iam_role" "task" {
  for_each = local.task_role_names

  name                 = "${local.name_prefix}-${each.key}"
  path                 = "/${local.name_prefix}/tasks/"
  permissions_boundary = "arn:aws:iam::${var.aws_account_id}:policy/${local.name_prefix}-task-boundary"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.aws_account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:ecs:${local.aws_region}:${var.aws_account_id}:*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "execution" {
  name = "${local.name_prefix}-execution"
  role = aws_iam_role.task["execution"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "RegistryLogin"
        Effect    = "Allow"
        Action    = "ecr:GetAuthorizationToken"
        Resource  = "*"
        Condition = { StringEquals = { "aws:RequestedRegion" = local.aws_region } }
      },
      {
        Sid      = "PullImages"
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = [for repository in aws_ecr_repository.app : repository.arn]
      },
      {
        Sid      = "WriteContainerLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = [for log_group in aws_cloudwatch_log_group.app : "${log_group.arn}:log-stream:*"]
      }
    ]
  })
}

resource "aws_iam_role_policy" "payments" {
  name = "${local.name_prefix}-payments-table"
  role = aws_iam_role.task["payments"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "PaymentsTable"
      Effect = "Allow"
      Action = [
        "dynamodb:ConditionCheckItem",
        "dynamodb:DeleteItem",
        "dynamodb:DescribeTable",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:Query",
        "dynamodb:UpdateItem"
      ]
      Resource = aws_dynamodb_table.payments.arn
    }]
  })
}

resource "aws_iam_role_policy" "gateway" {
  name = "${local.name_prefix}-gateway-table"
  role = aws_iam_role.task["hermes"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "GatewayTable"
      Effect   = "Allow"
      Action   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
      Resource = aws_dynamodb_table.gateway.arn
    }]
  })
}

resource "aws_iam_role_policy" "bedrock" {
  count = try(length(var.gateway_deployment.bedrock_model_arns), 0) > 0 ? 1 : 0

  name = "${local.name_prefix}-hermes-model"
  role = aws_iam_role.task["hermes"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "UseConfiguredBedrockModels"
      Effect   = "Allow"
      Action   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
      Resource = var.gateway_deployment.bedrock_model_arns
    }]
  })
}

resource "aws_iam_role_policy" "execution_secrets" {
  count = length(local.deployments) > 0 ? 1 : 0

  name = "${local.name_prefix}-execution-secrets"
  role = aws_iam_role.task["execution"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "InjectConfiguredRuntimeSecrets"
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = [for secret in data.aws_secretsmanager_secret.runtime : secret.arn]
    }]
  })
}

resource "aws_iam_role_policy" "belo_owner" {
  count = length(data.aws_secretsmanager_secret.belo_owner)

  name = "${local.name_prefix}-payments-belo-owner"
  role = aws_iam_role.task["payments"].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "StoreBeloOwnerToken"
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"]
      Resource = data.aws_secretsmanager_secret.belo_owner[0].arn
    }]
  })
}
