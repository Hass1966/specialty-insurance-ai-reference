# AWS reference deployment for the specialty underwriting agents. Region eu-west-2 (London).
#
#   main.tf        providers, variables, shared locals
#   network.tf     VPC across two AZs: public (ALB, NAT), private (ECS tasks), database (Aurora) subnets
#   endpoints.tf   VPC endpoints so Bedrock, SQS, SSM, ECR, Logs, S3 and DynamoDB stay off the internet
#   data.tf        Aurora PostgreSQL Serverless v2 (Multi-AZ), DynamoDB, SQS and DLQ, S3 log bucket, SSM
#   app.tf         ECR, ECS cluster, web and worker services, ALB, autoscaling
#   iam.tf         execution role and one least privilege task role per service
#   monitoring.tf  alarms on the DLQ, queue age, ALB errors and Aurora, to an SNS topic
#   outputs.tf
#
# What runs where:
#   web service     underwriter workbench and approval API, 2+ tasks behind the ALB
#   worker service  intake consumer and agents, 2+ tasks, scaled on SQS queue depth
# Both share LangGraph checkpoints and the audit log in Aurora, so a case paused by a worker can be
# approved through any web task.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.80" }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = var.name, ManagedBy = "terraform", DataClassification = "synthetic" }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

variable "region" {
  type    = string
  default = "eu-west-2"
}

variable "name" {
  type    = string
  default = "specialty-ai"
}

variable "image_tag" {
  type        = string
  description = "Tag of the image in the ECR repository created by app.tf, normally the git sha."
  default     = "latest"
}

variable "certificate_arn" {
  type        = string
  description = "ACM certificate for HTTPS. Leave empty for an HTTP only internal demo."
  default     = ""
}

variable "public" {
  type        = bool
  description = "false (default): internal ALB, reachable only inside the VPC or over VPN/Direct Connect. true: internet facing, restricted to allowed_cidrs."
  default     = false
}

variable "allowed_cidrs" {
  type        = list(string)
  description = "CIDRs allowed to reach the ALB. Set your own address for a public demo; never 0.0.0.0/0 without authentication in front."
  default     = ["10.0.0.0/8"]
}

variable "single_nat_gateway" {
  type        = bool
  description = "true saves cost for a demo; false gives one NAT gateway per AZ. NAT is only needed for the external policy admin API: AWS services use endpoints."
  default     = true
}

variable "llm_provider" {
  type        = string
  description = "extractive (no model, rules based text) or bedrock."
  default     = "bedrock"
}

variable "bedrock_model_id" {
  type        = string
  description = "Bedrock model or inference profile. Model access must be enabled in the account first."
  default     = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "web_min_tasks" {
  type    = number
  default = 2
}

variable "web_max_tasks" {
  type    = number
  default = 4
}

variable "worker_min_tasks" {
  type    = number
  default = 2
}

variable "worker_max_tasks" {
  type    = number
  default = 6
}

variable "aurora_min_acu" {
  type    = number
  default = 0.5
}

variable "aurora_max_acu" {
  type    = number
  default = 4
}

variable "alarm_email" {
  type        = string
  description = "Optional address subscribed to the alarm topic."
  default     = ""
}

variable "deletion_protection" {
  type        = bool
  description = "Set true outside a demo. Protects Aurora and keeps a final snapshot."
  default     = false
}

locals {
  azs          = ["${var.region}a", "${var.region}b"]
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  https        = var.certificate_arn != ""
  db_name      = "specialty_ai"
  kill_switch  = "/${var.name}/kill-switch"
  queue_name   = "${var.name}-submissions"
  app_port     = 8000
  log_days     = 90
  common_env = [
    { name = "AWS_REGION", value = var.region },
    { name = "SAI_DATA_DIR", value = "/app/data" },
    { name = "SAI_VAR_DIR", value = "/tmp/sai" },
    { name = "SAI_LLM_PROVIDER", value = var.llm_provider },
    { name = "SAI_LLM_MODEL", value = var.bedrock_model_id },
    { name = "SAI_DB_HOST", value = aws_rds_cluster.db.endpoint },
    { name = "SAI_DB_NAME", value = local.db_name },
    { name = "SAI_QUEUE_URL", value = aws_sqs_queue.submissions.url },
    { name = "SAI_DLQ_URL", value = aws_sqs_queue.dlq.url },
    { name = "SAI_IDEMPOTENCY_TABLE", value = aws_dynamodb_table.idempotency.name },
    { name = "SAI_KILL_SWITCH_PARAM", value = aws_ssm_parameter.kill_switch.name },
  ]
  # Aurora manages the master password in Secrets Manager; ECS injects only the JSON keys needed.
  db_secrets = [
    { name = "SAI_DB_USER", valueFrom = "${aws_rds_cluster.db.master_user_secret[0].secret_arn}:username::" },
    { name = "SAI_DB_PASSWORD", valueFrom = "${aws_rds_cluster.db.master_user_secret[0].secret_arn}:password::" },
  ]
}
