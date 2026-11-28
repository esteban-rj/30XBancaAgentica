output "ecr_repository_urls" {
  description = "Image repository URLs by service."
  value       = { for name, repository in aws_ecr_repository.app : name => repository.repository_url }
}

output "payments_table_name" {
  description = "DynamoDB table for payments when the persistent adapter is enabled."
  value       = aws_dynamodb_table.payments.name
}

output "gateway_table_name" {
  description = "DynamoDB table for WhatsApp binding and delivery deduplication."
  value       = aws_dynamodb_table.gateway.name
}

output "ecs_log_group_names" {
  description = "ECS log groups by service."
  value       = { for name, log_group in aws_cloudwatch_log_group.app : name => log_group.name }
}

output "ecs_cluster_name" {
  description = "Development Fargate cluster name."
  value       = aws_ecs_cluster.app.name
}

output "ecs_role_arns" {
  description = "Execution and application task role ARNs."
  value       = { for name, role in aws_iam_role.task : name => role.arn }
}

output "vpc_id" {
  description = "Development VPC ID."
  value       = aws_vpc.app.id
}

output "private_subnet_ids" {
  description = "Private subnet IDs by availability zone."
  value       = { for zone, subnet in aws_subnet.app : zone => subnet.id }
}

output "public_url" {
  description = "HTTPS origin of the hosted development payments simulator."
  value       = local.public_url
}

output "whatsapp_webhook_url" {
  description = "Public HTTPS webhook for the configured WhatsApp gateway."
  value       = var.gateway_deployment == null ? null : "${local.public_url}/whatsapp/webhook"
}

output "belo_oauth_callback_url" {
  description = "HTTPS callback to register for the optional belo OAuth client."
  value       = length(data.aws_secretsmanager_secret.belo_owner) == 0 ? null : "${local.public_url}/belo/callback"
}

output "load_balancer_dns_name" {
  description = "Load balancer DNS record target for a custom public hostname."
  value       = local.managed_https ? null : one(aws_lb.public[*].dns_name)
}

output "load_balancer_zone_id" {
  description = "Canonical load balancer zone ID for a Route 53 alias."
  value       = local.managed_https ? null : one(aws_lb.public[*].zone_id)
}

output "ecs_service_names" {
  description = "Hosted ECS services by application."
  value       = { for application, service in aws_ecs_service.app : application => service.name }
}
