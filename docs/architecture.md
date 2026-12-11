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

```mermaid
flowchart TB
  portal([Broker portal]) --> apigw[API Gateway<br/>WAF, auth]
  apigw --> sqs[(SQS submissions<br/>redrive to DLQ)]
  subgraph vpc[VPC, private subnets in 2 AZs]
    subgraph ecs[ECS Fargate]
      worker1[Intake consumer + agents<br/>AZ a]
      worker2[Intake consumer + agents<br/>AZ b]
      api1[Approval API + MCP server<br/>behind an internal ALB]
    end
    aurora[(Aurora PostgreSQL<br/>Multi-AZ: checkpoints, audit index)]
    ddb[(DynamoDB<br/>idempotency keys)]
    vec[(OpenSearch Serverless<br/>vector index)]
  end
  sqs --> worker1 & worker2
  worker1 & worker2 --> aurora & ddb & vec
  worker1 & worker2 -->|VPC endpoint| bedrock[Amazon Bedrock]
  worker1 & worker2 --> pas[Policy admin API]
  worker1 & worker2 --> s3[(S3 audit bucket<br/>object lock)]
  ssm[SSM parameter<br/>kill switch, model id] -.-> worker1 & worker2
  cw[CloudWatch + X-Ray<br/>DLQ reason alarms] -.-> sqs
  sm[Secrets Manager<br/>separate security account] -.-> worker1 & worker2
```

| Local component | AWS service |
|---|---|
| `WorkQueue` (SQLite) | SQS standard queue with a dead letter queue |
| `IdempotencyStore` | DynamoDB conditional put |
| LangGraph checkpoints, audit log | Aurora PostgreSQL; audit also to S3 with object lock |
| `HybridIndex` | OpenSearch Serverless (BM25 plus k-NN), or Bedrock Knowledge Bases |
| `BedrockLLM` | Amazon Bedrock through a VPC interface endpoint |
| `KillSwitch` file | SSM Parameter Store or AppConfig feature flag |
| Trace store | CloudWatch Logs and X-Ray, with the same trace id |
| Agent identities | One IAM role per agent, scoped to its tools |
