resource "aws_internet_gateway" "public" {
  count = local.hosted ? 1 : 0

  vpc_id = aws_vpc.app.id
  tags   = { Name = "${local.name_prefix}-public" }
}

resource "aws_subnet" "public" {
  for_each = local.hosted ? {
    us-east-2a = "10.42.2.0/24"
    us-east-2b = "10.42.3.0/24"
  } : {}

  vpc_id                  = aws_vpc.app.id
  availability_zone       = each.key
  cidr_block              = each.value
  map_public_ip_on_launch = false

  tags = { Name = "${local.name_prefix}-public-${each.key}" }
}

resource "aws_route_table" "public" {
  count = local.hosted ? 1 : 0

  vpc_id = aws_vpc.app.id
  tags   = { Name = "${local.name_prefix}-public" }
}

resource "aws_route" "public" {
  count = local.hosted ? 1 : 0

  route_table_id         = aws_route_table.public[0].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.public[0].id
}

resource "aws_route_table_association" "public" {
  for_each = aws_subnet.public

  subnet_id      = each.value.id
  route_table_id = aws_route_table.public[0].id
}

resource "aws_security_group" "load_balancer" {
  count = local.hosted ? 1 : 0

  name        = "${local.name_prefix}-load-balancer"
  description = "Configured ingress listener and ECS targets."
  vpc_id      = aws_vpc.app.id
}

resource "aws_security_group" "task" {
  for_each = local.deployments

  name        = "${local.name_prefix}-${each.key}"
  description = "Load balancer ingress and HTTPS egress for ${each.key}."
  vpc_id      = aws_vpc.app.id
}

resource "aws_vpc_security_group_ingress_rule" "public_https" {
  count = local.hosted && !local.managed_https ? 1 : 0

  security_group_id = aws_security_group.load_balancer[0].id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_security_group" "vpc_link" {
  count = local.managed_https ? 1 : 0

  name        = "${local.name_prefix}-vpc-link"
  description = "API Gateway VPC link to the internal load balancer."
  vpc_id      = aws_vpc.app.id
}

resource "aws_vpc_security_group_egress_rule" "vpc_link_to_load_balancer" {
  count = local.managed_https ? 1 : 0

  security_group_id            = aws_security_group.vpc_link[0].id
  referenced_security_group_id = aws_security_group.load_balancer[0].id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
}

resource "aws_vpc_security_group_ingress_rule" "vpc_link_to_load_balancer" {
  count = local.managed_https ? 1 : 0

  security_group_id            = aws_security_group.load_balancer[0].id
  referenced_security_group_id = aws_security_group.vpc_link[0].id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
}

resource "aws_vpc_security_group_egress_rule" "load_balancer_to_task" {
  for_each = local.deployments

  security_group_id            = aws_security_group.load_balancer[0].id
  referenced_security_group_id = aws_security_group.task[each.key].id
  ip_protocol                  = "tcp"
  from_port                    = local.ports[each.key]
  to_port                      = local.ports[each.key]
}

resource "aws_vpc_security_group_ingress_rule" "load_balancer_to_task" {
  for_each = local.deployments

  security_group_id            = aws_security_group.task[each.key].id
  referenced_security_group_id = aws_security_group.load_balancer[0].id
  ip_protocol                  = "tcp"
  from_port                    = local.ports[each.key]
  to_port                      = local.ports[each.key]
}

resource "aws_vpc_security_group_egress_rule" "task_https" {
  for_each = local.deployments

  security_group_id = aws_security_group.task[each.key].id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}
