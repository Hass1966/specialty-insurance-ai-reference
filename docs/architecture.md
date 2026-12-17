# Architecture

Kestrel Bay Specialty is a fictional insurer. Everything here runs locally with synthetic data; the
AWS view shows how the same components deploy.

## 1. Context (C4 level 1)

```mermaid
flowchart LR
  broker([Broker]) -->|submissions| sys
  uw([Underwriter]) -->|approves, overrides| sys
  ops([Platform operator]) -->|kill switch, replay| sys
  sys[Underwriting assistant<br/>this repository] -->|quotes, referrals| pas[(Policy administration<br/>system of record)]
  sys -->|explain only| llm[LLM<br/>Bedrock, Ollama or baseline]
  other([Other agents and tools]) -->|MCP, scoped| sys
```

## 2. Containers (C4 level 2)

```mermaid
flowchart TB
  subgraph intake[Intake]
    q[(Work queue<br/>visibility timeout, DLQ)]
    c[Consumer<br/>idempotency, retry with jitter,<br/>circuit breaker, timeout, backpressure]
    idem[(Idempotency store)]
    q --> c --> idem
  end
  subgraph agents[Underwriting workflow, LangGraph]
    a1[rules-agent<br/>assess] --> a2[evidence-agent<br/>gather evidence] --> a3[explainer-agent<br/>explain] --> a4[router-agent<br/>route and record]
    a4 -->|inside authority| done([quoted])
    a4 -->|otherwise| hitl{{human approval<br/>interrupt}}
  end
  subgraph rag[RAG]
    idx[(Hybrid index<br/>BM25 + TF-IDF)]
    gen[Generator<br/>grounding check, fails closed]
  end
  c --> a1
  a2 --> idx
  a3 --> gen
  a4 --> pas[(Policy admin)]
  audit[(Audit log<br/>append only)]
  ckpt[(Checkpoints)]
  agents -.-> audit
  agents -.-> ckpt
  mcp[MCP server<br/>scoped tools] --> idx
  ks{{Kill switch}} -.-> c
  ks -.-> agents
```

## 3. Underwriting workflow

| Step | Agent | Tools (scope) | On failure |
|---|---|---|---|
| assess | rules-agent | `assess_rules` (rules:execute) | error is audited and retried by intake |
| gather_evidence | evidence-agent | `search_guidelines` (guidelines:read) | degrade: no evidence, route to a human |
| explain | explainer-agent | `invoke_llm` (llm:invoke), behind its own circuit breaker | template explanation, route to a human |
| route | router-agent | none | deterministic |
| record | router-agent | policy admin upsert, idempotent by key | transient error, retried by intake |
| human_approval | person with the right scope | none | waits; checkpointed |

## 4. AWS deployment (eu-west-2)

Deployed by the Terraform in [infra/aws](../infra/aws). Three tiers across two availability zones; no
task, database or model call needs the internet, except the policy admin API through the NAT gateway.

```mermaid
flowchart TB
  users([Underwriters<br/>VPN, Direct Connect or allowed CIDRs]) --> alb
  portal([Broker portal or integration]) -->|SendMessage| sqs

  subgraph region[AWS eu-west-2]
    subgraph vpc[VPC 10.30.0.0/16]
      alb[Application Load Balancer<br/>HTTPS, TLS 1.3, access logs to S3]
      subgraph aza[Availability zone a]
        weba[web task<br/>workbench + approval API]
        wka[worker task<br/>intake consumer + agents]
        dbw[(Aurora writer)]
      end
      subgraph azb[Availability zone b]
        webb[web task<br/>workbench + approval API]
        wkb[worker task<br/>intake consumer + agents]
        dbr[(Aurora reader<br/>failover target)]
      end
      vpce[VPC endpoints<br/>Bedrock, SQS, SSM, Secrets Manager,<br/>ECR, Logs, KMS, S3, DynamoDB]
      nat[NAT gateway]
    end
    sqs[(SQS submissions)] -->|redrive| dlq[(SQS dead letter queue)]
    ddb[(DynamoDB<br/>idempotency keys, PITR)]
    bedrock[Amazon Bedrock<br/>explains, never decides]
    ssm[SSM parameter<br/>kill switch]
    sm[Secrets Manager<br/>Aurora password, rotated]
    cw[CloudWatch<br/>logs, Container Insights, alarms to SNS]
  end

  alb --> weba & webb
  sqs --> wka & wkb
  weba & webb & wka & wkb --> dbw
  dbw -. replication .- dbr
  wka & wkb --> ddb
  weba & webb & wka & wkb --> vpce --> bedrock
  vpce --> ssm & sm & sqs
  wka & wkb --> nat --> pas([Policy admin API])
```

| Tier | What | Resilience |
|---|---|---|
| Web | ALB to ECS Fargate `web` service (Graviton) | 2 to 4 tasks in 2 AZs, CPU target tracking, health checked, deployment circuit breaker with rollback |
| Application | ECS Fargate `worker` service, long polling SQS | 2 to 6 tasks in 2 AZs, scaled on submissions waiting per worker |
| Data | Aurora PostgreSQL Serverless v2: LangGraph checkpoints, audit log | Writer and reader in different AZs, 14 day backups, KMS encrypted |
| Messaging | SQS with a dead letter queue, DynamoDB idempotency table | Managed, multi AZ; DLQ kept 14 days for replay |

Shared state is the point of the design: a case paused by a worker in AZ a can be approved by an
underwriter whose request lands on a web task in AZ b, because both read the same checkpoint in Aurora
(`tests/test_cloud.py::test_postgres_state_is_shared_between_tasks`).

| Local component | AWS | Code |
|---|---|---|
| `WorkQueue` (SQLite) | SQS standard queue with a dead letter queue | `cloud/aws.py` `SqsWorkQueue` |
| `IdempotencyStore` | DynamoDB conditional put, TTL | `cloud/aws.py` `DynamoIdempotencyStore` |
| LangGraph checkpoints, audit log | Aurora PostgreSQL; audit append only by grants (`infra/aws/sql/app_role.sql`) | `cloud/postgres.py` |
| `KillSwitch` file | SSM parameter, read at most every 3 seconds per task | `cloud/aws.py` `SsmKillSwitch` |
| `BedrockLLM` | Amazon Bedrock through a VPC interface endpoint | `rag/generator.py` |
| `HybridIndex` | In process, built from the guidelines in the image at start up | unchanged; OpenSearch Serverless or Bedrock Knowledge Bases when the corpus outgrows memory |
| Service identities | One IAM task role per service (web, worker), least privilege | `infra/aws/iam.tf` |
| Agent identities | Tool scopes per agent inside the service, checked and audited on every call | `agents/governance.py` |

Not in this Terraform, on purpose: authentication in front of the workbench (put Cognito or your
identity provider on the ALB listener, and take the approver's role from their token rather than the
form), WAF, and a remote state backend. All three depend on the organisation deploying it.
