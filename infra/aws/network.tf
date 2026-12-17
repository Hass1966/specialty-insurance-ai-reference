module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.13"

  name             = var.name
  cidr             = "10.30.0.0/16"
  azs              = local.azs
  public_subnets   = ["10.30.1.0/24", "10.30.2.0/24"]   # ALB (when public) and NAT gateways
  private_subnets  = ["10.30.11.0/24", "10.30.12.0/24"] # ECS tasks, internal ALB, endpoints
  database_subnets = ["10.30.21.0/24", "10.30.22.0/24"] # Aurora, no route to the internet

  enable_nat_gateway     = true
  single_nat_gateway     = var.single_nat_gateway
  one_nat_gateway_per_az = !var.single_nat_gateway
  enable_dns_hostnames   = true # needed for private DNS on the interface endpoints
  enable_dns_support     = true

  create_database_subnet_group       = true
  create_database_subnet_route_table = true

  enable_flow_log                      = true
  create_flow_log_cloudwatch_log_group = true
  create_flow_log_cloudwatch_iam_role  = true
  flow_log_max_aggregation_interval    = 60
}

resource "aws_security_group" "alb" {
  name        = "${var.name}-alb"
  description = "Load balancer: HTTPS (and HTTP redirect) from allowed CIDRs only"
  vpc_id      = module.vpc.vpc_id

  dynamic "ingress" {
    for_each = local.https ? [443, 80] : [80]
    content {
      from_port   = ingress.value
      to_port     = ingress.value
      protocol    = "tcp"
      cidr_blocks = var.allowed_cidrs
    }
  }

  egress {
    from_port       = local.app_port
    to_port         = local.app_port
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
}

resource "aws_security_group" "app" {
  name        = "${var.name}-app"
  description = "ECS tasks: app port from the ALB only; egress for AWS endpoints, Aurora and the policy admin API"
  vpc_id      = module.vpc.vpc_id

  egress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = module.vpc.database_subnets_cidr_blocks
  }
}

# Separate rule to break the ALB <-> app security group cycle.
resource "aws_security_group_rule" "app_from_alb" {
  type                     = "ingress"
  security_group_id        = aws_security_group.app.id
  source_security_group_id = aws_security_group.alb.id
  from_port                = local.app_port
  to_port                  = local.app_port
  protocol                 = "tcp"
  description              = "App port from the load balancer"
}

resource "aws_security_group" "db" {
  name        = "${var.name}-db"
  description = "Aurora: PostgreSQL from the ECS tasks only"
  vpc_id      = module.vpc.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
}
