# One role per service, each with only what that service does. The agents inside a service are
# further limited by the tool scopes in governance.py, which are checked and audited on every call.

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:ecs:${var.region}:${local.account_id}:*"]
    }
  }
}

# Execution role: used by ECS itself to pull the image, write logs and read the database secret.
resource "aws_iam_role" "execution" {
  name               = "${var.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_rds_cluster.db.master_user_secret[0].secret_arn]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "db-secret"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

resource "aws_iam_role" "task" {
  for_each           = toset(["web", "worker"])
  name               = "${var.name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

locals {
  # Cross region inference profiles route to foundation models in several EU regions.
  bedrock_resources = [
    "arn:${local.partition}:bedrock:${var.region}:${local.account_id}:inference-profile/${var.bedrock_model_id}",
    "arn:${local.partition}:bedrock:*::foundation-model/${replace(var.bedrock_model_id, "/^(eu|us|apac|global)\\./", "")}",
  ]
}

# Web: reads cases, sends submissions to the queue, invokes the model for "Ask the guidelines",
# and can flip the kill switch (the button in the workbench).
data "aws_iam_policy_document" "web" {
  statement {
    sid       = "SendSubmissions"
    actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.submissions.arn]
  }
  statement {
    sid       = "KillSwitch"
    actions   = ["ssm:GetParameter", "ssm:PutParameter"]
    resources = [aws_ssm_parameter.kill_switch.arn]
  }
  statement {
    sid       = "Bedrock"
    actions   = ["bedrock:InvokeModel"] # the Converse API is authorised by InvokeModel
    resources = local.bedrock_resources
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
  }
}

# Worker: consumes the queue, writes dead letters, records idempotency keys, reads the kill switch
# (it cannot change it) and invokes the model to explain decisions.
data "aws_iam_policy_document" "worker" {
  statement {
    sid = "ConsumeSubmissions"
    actions = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility",
    "sqs:SendMessage", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.submissions.arn]
  }
  statement {
    sid       = "DeadLetters"
    actions   = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.dlq.arn]
  }
  statement {
    sid       = "Idempotency"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.idempotency.arn]
  }
  statement {
    sid       = "KillSwitchRead"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.kill_switch.arn]
  }
  statement {
    sid       = "Bedrock"
    actions   = ["bedrock:InvokeModel"] # the Converse API is authorised by InvokeModel
    resources = local.bedrock_resources
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "task" {
  for_each = { web = data.aws_iam_policy_document.web.json, worker = data.aws_iam_policy_document.worker.json }
  name     = "${each.key}-least-privilege"
  role     = aws_iam_role.task[each.key].id
  policy   = each.value
}
