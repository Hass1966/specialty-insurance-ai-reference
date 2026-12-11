# ADR 0002: Durable queue, idempotency, retries and dead letters for intake

**Status:** accepted

## Context

Brokers send submissions at any time, sometimes twice. Processing a submission calls the policy
administration system, which can be slow or down. A submission must never be lost, never produce two
quotes, and never block the processing of others.

## Decision

* Intake is a durable work queue with at least once delivery and a visibility timeout
  (`intake/queue.py`). A worker that dies mid message does not lose it.
* Every message carries an idempotency key (submission id and version). The result is stored under
  that key before the message is acked, so a redelivery returns the first result instead of running
  again. The policy admin call is an upsert on the same key, so a retry after a timeout updates one
  record.
* Errors are classified at the boundary:
  * `PermanentError` (malformed message, invalid data): dead lettered at once with the reason.
  * `TransientError` (timeouts, 5xx, throttling): retried with exponential backoff and full jitter, up
    to a maximum, then dead lettered.
* The handler runs behind a circuit breaker and a timeout. While the circuit is open the consumer
  stops pulling work (backpressure), and a call refused by the open circuit does not use the
  message's retry budget (see [PM-001](../postmortems/PM-001-policy-admin-outage.md)).
* Dead letters keep their reason and attempt count. Replay is an explicit operator action by message
  id.

## Mapping to managed services

| This repository | Amazon SQS | RabbitMQ | Kafka |
|---|---|---|---|
| `send` | `SendMessage` | publish | produce |
| `receive` with visibility timeout | `ReceiveMessage`, `VisibilityTimeout` | consume with manual ack | poll; commit offset after processing |
| `release(delay)` | `ChangeMessageVisibility` | nack to a delay queue with TTL | write to a retry topic |
| `dead_letter` | redrive policy, `maxReceiveCount` | dead letter exchange | dead letter topic |
| `replay` | DLQ redrive | shovel back to the main queue | replay from the DLQ topic |
| idempotency store | DynamoDB conditional put | same | same; offsets alone are not enough |

SQLite is used here so the whole system runs and is tested on a laptop with no infrastructure.

## Consequences

* Duplicate delivery is safe by construction and tested.
* Ordering is not guaranteed and is not needed: each submission is independent. Where ordering
  matters (endorsements to one policy), use an SQS FIFO message group or a Kafka partition key.
