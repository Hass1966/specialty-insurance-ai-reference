"""The AWS and PostgreSQL adapters keep the local semantics.

SQS, DynamoDB and SSM run against moto. The PostgreSQL tests need a server: set SAI_TEST_DATABASE_URL
(CI starts one as a service container); without it they are skipped.
"""

import os
import uuid
from dataclasses import replace

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from specialty_ai.agents import build_service  # noqa: E402
from specialty_ai.cloud.aws import DynamoIdempotencyStore, SqsWorkQueue, SsmKillSwitch  # noqa: E402
from specialty_ai.intake import CircuitBreaker, IntakeConsumer, PermanentError, RetryPolicy  # noqa: E402

REGION = "eu-west-2"


@pytest.fixture()
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    with moto.mock_aws():
        sqs = boto3.client("sqs", region_name=REGION)
        dlq = sqs.create_queue(QueueName="submissions-dlq")["QueueUrl"]
        q = sqs.create_queue(QueueName="submissions")["QueueUrl"]
        ddb = boto3.client("dynamodb", region_name=REGION)
        ddb.create_table(TableName="idem", BillingMode="PAY_PER_REQUEST",
                         KeySchema=[{"AttributeName": "key", "KeyType": "HASH"}],
                         AttributeDefinitions=[{"AttributeName": "key", "AttributeType": "S"}])
        yield {"sqs": sqs, "q": q, "dlq": dlq, "ddb": ddb, "ssm": boto3.client("ssm", region_name=REGION)}


def queue(aws):
    return SqsWorkQueue(aws["q"], aws["dlq"], client=aws["sqs"], wait_s=0)


def test_sqs_round_trip_and_ack(aws):
    q = queue(aws)
    q.send("submissions", {"x": 1}, "S-1:v1", "t1")
    [m] = q.receive("submissions", 5)
    assert (m.body, m.idempotency_key, m.trace_id, m.attempts) == ({"x": 1}, "S-1:v1", "t1", 1)
    q.ack(m.message_id)
    assert q.counts("submissions")["ready"] == 0


def test_sqs_release_counts_an_attempt_but_a_refund_does_not(aws):
    q = queue(aws)
    q.send("submissions", {"x": 1}, "S-1:v1")
    [m] = q.receive("submissions")
    q.release(m.message_id, 0)
    [m] = q.receive("submissions")
    assert m.attempts == 2
    q.release(m.message_id, 0, refund_attempt=True)
    [m] = q.receive("submissions")
    assert m.attempts == 2  # the refunded try did not use up the retry budget


def test_sqs_dead_letter_and_replay(aws):
    q = queue(aws)
    q.send("submissions", {"x": 1}, "S-1:v1")
    [m] = q.receive("submissions")
    q.dead_letter(m.message_id, "permanent: bad data")
    assert q.counts("submissions") == {"ready": 0, "inflight": 0, "dead": 1}
    dead = aws["sqs"].receive_message(QueueUrl=aws["dlq"], MessageAttributeNames=["All"], VisibilityTimeout=0)
    assert dead["Messages"][0]["MessageAttributes"]["dead_reason"]["StringValue"] == "permanent: bad data"
    assert q.replay("submissions") == 1
    [m] = q.receive("submissions")
    assert m.idempotency_key == "S-1:v1" and m.attempts == 1


def test_dynamo_idempotency_first_writer_wins(aws):
    idem = DynamoIdempotencyStore("idem", client=aws["ddb"])
    assert idem.get("k") is None
    assert idem.put("k", {"status": "quoted"}) is True
    assert idem.put("k", {"status": "other"}) is False
    assert idem.get("k") == {"status": "quoted"}


def test_ssm_kill_switch(aws):
    ks = SsmKillSwitch("/specialty-ai/kill-switch", client=aws["ssm"], cache_s=0)
    assert ks.reason() is None
    ks.engage("incident 42")
    assert ks.reason() == "incident 42"
    with pytest.raises(Exception, match="incident 42"):
        ks.check()
    ks.release()
    assert ks.reason() is None


def test_consumer_end_to_end_on_sqs_and_dynamodb(aws, submissions):
    from specialty_ai.agents import build_service as bs

    svc = bs()
    q, idem = queue(aws), DynamoIdempotencyStore("idem", client=aws["ddb"])
    for sid in ("S-1001", "S-1003"):
        q.send("submissions", submissions[sid], f"{sid}:v1")
    q.send("submissions", submissions["S-1001"], "S-1001:v1")  # duplicate delivery from the portal
    c = IntakeConsumer(q, idem, svc.handle, CircuitBreaker("pas"), retry=RetryPolicy(max_attempts=3))
    while c.run_once():
        pass
    assert idem.get("S-1001:v1")["status"] == "quoted"
    assert idem.get("S-1003:v1")["status"] == "awaiting_approval"
    assert c.metrics["processed"] == 2 and c.metrics["duplicate_skipped"] == 1


def test_permanent_error_goes_to_the_dlq(aws):
    q, idem = queue(aws), DynamoIdempotencyStore("idem", client=aws["ddb"])
    q.send("submissions", {"bad": True}, "BAD:v1")

    def handler(body, msg):
        raise PermanentError("schema")

    c = IntakeConsumer(q, idem, handler, CircuitBreaker("pas"))
    c.run_once()
    assert q.counts("submissions")["dead"] == 1


PG = os.environ.get("SAI_TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set SAI_TEST_DATABASE_URL to run the PostgreSQL tests")
def test_postgres_state_is_shared_between_tasks(settings, submissions):
    """Two service instances on one database behave like two ECS tasks: a case paused on one is
    approved on the other, and both see the same append only audit trail."""
    s = replace(settings, database_url=PG)
    task_a, task_b = build_service(s), build_service(s)
    body = {**submissions["S-1002"], "submission_id": f"PG-{uuid.uuid4().hex[:8]}"}
    key = f"{body['submission_id']}:v1"
    assert task_a.handle(body)["status"] == "awaiting_approval"
    out = task_b.approve(key, "ana", "underwriter")
    assert out["status"] == "approved"
    actors = [r["actor"] for r in task_a.audit.timeline(key)]
    assert "human:ana" in actors and "rules-agent" in actors
