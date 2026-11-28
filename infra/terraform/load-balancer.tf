locals {
  ingress_listener_arn = local.managed_https ? one(aws_lb_listener.internal[*].arn) : one(aws_lb_listener.https[*].arn)
}

resource "aws_lb" "public" {
  count = local.hosted ? 1 : 0

  name                       = "${local.name_prefix}-ingress"
  internal                   = local.managed_https
  load_balancer_type         = "application"
  subnets                    = local.managed_https ? values(aws_subnet.app)[*].id : values(aws_subnet.public)[*].id
  security_groups            = [aws_security_group.load_balancer[0].id]
  drop_invalid_header_fields = true
  desync_mitigation_mode     = local.managed_https ? "defensive" : "strictest"
  preserve_host_header       = true
  idle_timeout               = 180

  depends_on = [aws_route.public, aws_route_table_association.public]
}

resource "aws_lb_target_group" "app" {
  for_each = local.deployments

  name                 = "${local.name_prefix}-${each.key}"
  vpc_id               = aws_vpc.app.id
  port                 = local.ports[each.key]
  protocol             = "HTTP"
  target_type          = "ip"
  deregistration_delay = 120

  health_check {
    path                = "/health"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "https" {
  count = local.hosted && !local.managed_https ? 1 : 0

  load_balancer_arn                                            = aws_lb.public[0].arn
  port                                                         = 443
  protocol                                                     = "HTTPS"
  ssl_policy                                                   = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn                                              = var.public_endpoint.certificate_arn
  routing_http_response_server_enabled                         = false
  routing_http_response_strict_transport_security_header_value = "max-age=31536000"

  default_action {
    type = "fixed-response"

    fixed_response {
      content_type = "text/plain"
      status_code  = "404"
      message_body = "Not found"
    }
  }
}

resource "aws_lb_listener" "internal" {
  count = local.managed_https ? 1 : 0

  load_balancer_arn = aws_lb.public[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"

    fixed_response {
      content_type = "text/plain"
      status_code  = "404"
      message_body = "Not found"
    }
  }
}

resource "aws_lb_listener_rule" "payments" {
  count = local.hosted ? 1 : 0

  listener_arn = local.ingress_listener_arn
  priority     = 20

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["payments"].arn
  }

  dynamic "condition" {
    for_each = local.managed_https ? [] : [local.public_hostname]
    content {
      host_header {
        values = [condition.value]
      }
    }
  }

  dynamic "condition" {
    for_each = local.managed_https ? [local.public_hostname] : []
    content {
      http_header {
        http_header_name = "x-bank-public-host"
        values           = [condition.value]
      }
    }
  }
}

resource "aws_lb_listener_rule" "gateway" {
  count = contains(keys(local.deployments), "gateway") ? 1 : 0

  listener_arn = local.ingress_listener_arn
  priority     = 10

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["gateway"].arn
  }

  dynamic "condition" {
    for_each = local.managed_https ? [] : [local.public_hostname]
    content {
      host_header {
        values = [condition.value]
      }
    }
  }

  dynamic "condition" {
    for_each = local.managed_https ? [local.public_hostname] : []
    content {
      http_header {
        http_header_name = "x-bank-public-host"
        values           = [condition.value]
      }
    }
  }

  condition {
    path_pattern {
      values = ["/whatsapp/webhook", "/whatsapp/connector/poll", "/whatsapp/connector/result"]
    }
  }
}
