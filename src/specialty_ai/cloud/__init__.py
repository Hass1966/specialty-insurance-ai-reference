"""Cloud adapters, chosen by environment variables (see config.Settings).

Imports are lazy so a local install without the `aws` extra never needs boto3 or psycopg.
"""

from __future__ import annotations

from typing import Any

from ..config import Settings


def make_queue(s: Settings) -> tuple[Any, Any]:
    """The work queue and idempotency store: SQS and DynamoDB when configured, SQLite otherwise."""
    if s.queue_url:
        from .aws import DynamoIdempotencyStore, SqsWorkQueue

        return SqsWorkQueue(s.queue_url, s.dlq_url), DynamoIdempotencyStore(s.idempotency_table)
    from ..intake.queue import IdempotencyStore, WorkQueue

    return WorkQueue(s.db("queue")), IdempotencyStore(s.db("idempotency"))
