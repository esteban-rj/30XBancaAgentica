output "ecr_repository_urls" {
  description = "Image repository URLs by service."
  value       = { for name, repository in aws_ecr_repository.app : name => repository.repository_url }
}

output "payments_table_name" {
  description = "DynamoDB table for payments when the persistent adapter is enabled."
  value       = aws_dynamodb_table.payments.name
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
