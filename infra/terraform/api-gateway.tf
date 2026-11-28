resource "aws_apigatewayv2_api" "public" {
  count = local.managed_https ? 1 : 0

  name          = "${local.name_prefix}-https"
  protocol_type = "HTTP"
  tags          = { Name = "${local.name_prefix}-https" }
}

resource "aws_apigatewayv2_vpc_link" "public" {
  count = local.managed_https ? 1 : 0

  name               = "${local.name_prefix}-https"
  security_group_ids = [aws_security_group.vpc_link[0].id]
  subnet_ids         = [for subnet in aws_subnet.app : subnet.id]
  tags               = { Name = "${local.name_prefix}-https" }

  depends_on = [
    aws_vpc_security_group_egress_rule.vpc_link_to_load_balancer,
    aws_vpc_security_group_ingress_rule.vpc_link_to_load_balancer,
  ]
}

resource "aws_apigatewayv2_integration" "public" {
  count = local.managed_https ? 1 : 0

  api_id                 = aws_apigatewayv2_api.public[0].id
  connection_type        = "VPC_LINK"
  connection_id          = aws_apigatewayv2_vpc_link.public[0].id
  integration_type       = "HTTP_PROXY"
  integration_uri        = aws_lb_listener.internal[0].arn
  integration_method     = "ANY"
  payload_format_version = "1.0"
  timeout_milliseconds   = 30000

  request_parameters = {
    "overwrite:path"                      = "$request.path"
    "overwrite:header.x-bank-public-host" = local.public_hostname
  }
}

resource "aws_apigatewayv2_route" "public" {
  count = local.managed_https ? 1 : 0

  api_id    = aws_apigatewayv2_api.public[0].id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.public[0].id}"
}

resource "aws_apigatewayv2_stage" "public" {
  count = local.managed_https ? 1 : 0

  api_id      = aws_apigatewayv2_api.public[0].id
  name        = "$default"
  auto_deploy = true
  tags        = { Name = "${local.name_prefix}-https" }

  depends_on = [aws_apigatewayv2_route.public]
}
