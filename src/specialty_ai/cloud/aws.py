"""AWS adapters with the same interfaces as the local versions.

    WorkQueue        -> SqsWorkQueue            (SQS standard queue plus a dead letter queue)
    IdempotencyStore -> DynamoIdempotencyStore  (DynamoDB conditional put)
    KillSwitch       -> SsmKillSwitch           (SSM parameter, so one change stops every task)

The consumer, the retry policy and the circuit breaker do not change: that is the point of ADR 0002.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import boto3

from ..agents.governance import KillSwitchEngaged
from ..intake.queue import Message
from ..intake.resilience import Clock

SQS_MAX_DELAY_S = 900          # SQS DelaySeconds limit
SQS_MAX_VISIBILITY_S = 43_200  # SQS visibility timeout limit (12 hours)


def _attr(value: str) -> dict[str, str]:
    return {"DataType": "String", "StringValue": value}


class SqsWorkQueue:
    """Maps the local WorkQueue onto SQS.

    * ack deletes the message; release changes its visibility, which is SQS's own delayed redelivery.
    * dead_letter sends the message to the DLQ with the reason as an attribute, then deletes it. The
      queue's redrive policy (maxReceiveCount) stays as a safety net for a message that crashes a task.
    * A refunded attempt (the circuit breaker refused the call, so nothing was tried) is re-sent with
      the attempts already used carried in an attribute, because SQS's receive count cannot go down.
    """

    def __init__(self, queue_url: str, dlq_url: str, *, client: Any = None, wait_s: int = 10,
                 visibility_timeout_s: int = 60):
        self.url, self.dlq_url = queue_url, dlq_url
        self.sqs = client or boto3.client("sqs")
        self.wait_s, self.visibility_timeout_s = wait_s, visibility_timeout_s
        self.clock = Clock()
        self._inflight: dict[str, dict[str, Any]] = {}

    def send(self, queue: str, body: dict[str, Any], idempotency_key: str, trace_id: str | None = None,
             carried_attempts: int = 0, delay_s: float = 0, url: str | None = None) -> str:
        r = self.sqs.send_message(
            QueueUrl=url or self.url, MessageBody=json.dumps(body), DelaySeconds=int(min(delay_s, SQS_MAX_DELAY_S)),
            MessageAttributes={"idempotency_key": _attr(idempotency_key),
                               "trace_id": _attr(trace_id or uuid.uuid4().hex[:16]),
                               "carried_attempts": {"DataType": "Number", "StringValue": str(carried_attempts)}})
        return r["MessageId"]

    def receive(self, queue: str, max_messages: int = 1) -> list[Message]:
        r = self.sqs.receive_message(QueueUrl=self.url, MaxNumberOfMessages=min(max_messages, 10),
                                     WaitTimeSeconds=self.wait_s, VisibilityTimeout=self.visibility_timeout_s,
                                     MessageSystemAttributeNames=["ApproximateReceiveCount"],
                                     MessageAttributeNames=["All"])
        out = []
        for m in r.get("Messages", []):
            attrs = m.get("MessageAttributes", {})
            carried = int(attrs.get("carried_attempts", {}).get("StringValue", "0"))
            attempts = int(m["Attributes"]["ApproximateReceiveCount"]) + carried
            msg = Message(m["ReceiptHandle"], queue, json.loads(m["Body"]), attempts,
                          attrs["idempotency_key"]["StringValue"], attrs.get("trace_id", {}).get("StringValue", ""))
            self._inflight[msg.message_id] = {"body": msg.body, "key": msg.idempotency_key, "trace": msg.trace_id,
                                              "attempts": attempts}
            out.append(msg)
        return out

    def ack(self, message_id: str) -> None:
        self.sqs.delete_message(QueueUrl=self.url, ReceiptHandle=message_id)
        self._inflight.pop(message_id, None)

    def release(self, message_id: str, delay_s: float, refund_attempt: bool = False) -> None:
        if refund_attempt and message_id in self._inflight:
            m = self._inflight[message_id]
            self.send("", m["body"], m["key"], m["trace"], carried_attempts=max(m["attempts"] - 1, 0), delay_s=delay_s)
            self.ack(message_id)
            return
        self.sqs.change_message_visibility(QueueUrl=self.url, ReceiptHandle=message_id,
                                           VisibilityTimeout=int(min(delay_s, SQS_MAX_VISIBILITY_S)))
        self._inflight.pop(message_id, None)

    def dead_letter(self, message_id: str, reason: str) -> None:
        m = self._inflight.get(message_id)
        if m:
            self.sqs.send_message(
                QueueUrl=self.dlq_url, MessageBody=json.dumps(m["body"]),
                MessageAttributes={"idempotency_key": _attr(m["key"]), "trace_id": _attr(m["trace"] or "-"),
                                   "dead_reason": _attr(reason[:1000]), "attempts": _attr(str(m["attempts"]))})
        self.ack(message_id)

    def replay(self, queue: str, message_ids: list[str] | None = None) -> int:
        """Move dead letters back with a fresh attempt count. Idempotency keys are kept."""
        moved = 0
        while True:
            r = self.sqs.receive_message(QueueUrl=self.dlq_url, MaxNumberOfMessages=10, WaitTimeSeconds=0,
                                         MessageAttributeNames=["All"])
            batch = r.get("Messages", [])
            if not batch:
                return moved
            for m in batch:
                a = m.get("MessageAttributes", {})
                if message_ids and m["MessageId"] not in message_ids:
                    continue
                self.send(queue, json.loads(m["Body"]), a["idempotency_key"]["StringValue"],
                          a.get("trace_id", {}).get("StringValue"))
                self.sqs.delete_message(QueueUrl=self.dlq_url, ReceiptHandle=m["ReceiptHandle"])
                moved += 1

    def counts(self, queue: str) -> dict[str, int]:
        names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
        q = self.sqs.get_queue_attributes(QueueUrl=self.url, AttributeNames=names)["Attributes"]
        d = self.sqs.get_queue_attributes(QueueUrl=self.dlq_url, AttributeNames=names[:1])["Attributes"]
        return {"ready": int(q[names[0]]), "inflight": int(q[names[1]]), "dead": int(d[names[0]])}


class DynamoIdempotencyStore:
    """Partition key `key`; the result is kept as JSON. Items expire after `ttl_days` through DynamoDB TTL."""

    def __init__(self, table: str, *, client: Any = None, ttl_days: int = 30):
        self.table, self.ttl_s = table, ttl_days * 86_400
        self.ddb = client or boto3.client("dynamodb")

    def get(self, key: str) -> dict[str, Any] | None:
        item = self.ddb.get_item(TableName=self.table, Key={"key": {"S": key}}, ConsistentRead=True).get("Item")
        return json.loads(item["result"]["S"]) if item else None

    def put(self, key: str, result: dict[str, Any]) -> bool:
        try:
            self.ddb.put_item(
                TableName=self.table, ConditionExpression="attribute_not_exists(#k)",
                ExpressionAttributeNames={"#k": "key"},
                Item={"key": {"S": key}, "result": {"S": json.dumps(result, default=str)},
                      "expires_at": {"N": str(int(time.time()) + self.ttl_s)}})
            return True
        except self.ddb.exceptions.ConditionalCheckFailedException:
            return False


class SsmKillSwitch:
    """The parameter holds "off" when released, or the reason when engaged. Read at most every
    `cache_s` seconds per task, so the agents notice within seconds without throttling SSM."""

    OFF = "off"

    def __init__(self, name: str, *, client: Any = None, cache_s: float = 3.0):
        self.name, self.cache_s = name, cache_s
        self.ssm = client or boto3.client("ssm")
        self._cached: tuple[float, str | None] | None = None

    def engage(self, reason: str) -> None:
        self.ssm.put_parameter(Name=self.name, Value=reason or "engaged", Type="String", Overwrite=True)
        self._cached = None

    def release(self) -> None:
        self.ssm.put_parameter(Name=self.name, Value=self.OFF, Type="String", Overwrite=True)
        self._cached = None

    def reason(self) -> str | None:
        now = time.monotonic()
        if self._cached and now - self._cached[0] < self.cache_s:
            return self._cached[1]
        try:
            value = self.ssm.get_parameter(Name=self.name)["Parameter"]["Value"]
        except self.ssm.exceptions.ParameterNotFound:
            value = self.OFF
        reason = None if value.strip().lower() == self.OFF else value
        self._cached = (now, reason)
        return reason

    def check(self) -> None:
        r = self.reason()
        if r:
            raise KillSwitchEngaged(f"kill switch engaged: {r}")
