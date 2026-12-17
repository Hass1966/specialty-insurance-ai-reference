# AWS deployment

Terraform for the underwriting agents in eu-west-2. The diagram and the reasoning are in
[architecture section 4](../../docs/architecture.md#4-aws-deployment-eu-west-2).

## What it builds

| File | Resources |
|---|---|
| `network.tf` | VPC over two AZs with public, private and database subnets, NAT, flow logs, security groups |
| `endpoints.tf` | Interface endpoints (Bedrock runtime, SQS, SSM, Secrets Manager, ECR, Logs, KMS) and S3 and DynamoDB gateway endpoints |
| `data.tf` | Aurora PostgreSQL Serverless v2 (writer and reader in separate AZs), DynamoDB, SQS and DLQ, SSM kill switch, S3 log bucket, KMS key |
| `app.tf` | ECR, ECS cluster, `web` and `worker` services on Fargate Graviton, ALB, autoscaling |
| `iam.tf` | Execution role, and one least privilege task role per service |
| `monitoring.tf` | Alarms on the DLQ, queue age, ALB 5xx, unhealthy tasks and Aurora CPU, to SNS |
| `sql/app_role.sql` | Optional: an application database role that can only append to the audit table |

## Before you start

1. Enable access to the Bedrock model in the account (Bedrock console, Model access). The default is
   the EU cross region inference profile for Claude Haiku 4.5; change `bedrock_model_id` to use another.
   Set `llm_provider=extractive` to run with no model at all.
2. For HTTPS, an ACM certificate in eu-west-2 (`certificate_arn`). Without it the ALB serves HTTP and
   should stay internal.
3. Add a remote state backend (S3 with locking) before anyone else applies this.

## Deploy

```bash
terraform init
terraform apply -target=aws_ecr_repository.app            # the registry first, so there is somewhere to push
docker buildx build --platform linux/arm64 -t "$(terraform output -raw ecr_repository_url):$(git rev-parse --short HEAD)" --push ../..
terraform apply -var image_tag=$(git rev-parse --short HEAD)
```

For a short demo from your own machine: `-var public=true -var 'allowed_cidrs=["<your ip>/32"]'`.
The workbench has no login of its own, so never open it wider without an identity provider in front.

## Operate

| Task | Command |
|---|---|
| Stop every agent | `aws ssm put-parameter --overwrite --name /specialty-ai/kill-switch --value "incident 42"` |
| Resume | `aws ssm put-parameter --overwrite --name /specialty-ai/kill-switch --value off` |
| See why a submission was dead lettered | read the `dead_reason` attribute on the message in the DLQ |
| Replay dead letters after a fix | `SqsWorkQueue.replay` (keeps idempotency keys), or SQS redrive in the console |
| Roll back a bad release | automatic: the ECS deployment circuit breaker rolls back when new tasks fail health checks |

## Cost

It is not free while idle: the interface endpoints, NAT gateway, Aurora minimum capacity and four
Fargate tasks run around the clock. Check the AWS Pricing Calculator for your region before applying,
and `terraform destroy` after a demo. For a cheaper demo, set `web_min_tasks=1`, `worker_min_tasks=1`
and keep `single_nat_gateway=true`, at the cost of the two AZ redundancy.
