"""Measure consumer insert throughput: preload a scratch topic, then drain it.

    python scripts/scale_consumer.py [--events 1000000] [--batches 500,5000,20000]

Uses its own topic, consumer group and the scale-test ClickHouse database.
"""
import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

from scale_common import BASE_ORG, DATABASE, ROOT, client

from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic

from app.config import settings

TOPIC = "scale-call-outcomes"
DLQ = "scale-call-outcomes-dlq"
PARAMETERS = ("greeting", "identity_verification", "disclosure", "closing")


def events(count: int):
    """3 call.completed for every call.analyzed (4 parameters)."""
    now = datetime.now(timezone.utc) - timedelta(days=1)
    made = 0
    while made < count:
        call = {"schema_version": 1, "call_id": uuid.uuid4().hex, "client_id": BASE_ORG,
                "call_started_at": (now - timedelta(seconds=made % 86400)).isoformat()}
        for _ in range(3):
            yield call["call_id"], {
                **call, "call_id": uuid.uuid4().hex, "event_type": "call.completed",
                "event_id": str(uuid.uuid4()), "lead_id": str(uuid.uuid4()), "customer_id": "cust-1",
                "campaign_id": "camp-1", "call_status": "answered", "duration_seconds": 42,
                "language": "hi", "event_version": 1,
                "lead_attributes": {"city": "Pune", "loan_type": "home", "dpd": "12"},
            }
        yield call["call_id"], {
            **call, "event_type": "call.analyzed", "event_id": str(uuid.uuid4()),
            "analysis_run_id": str(uuid.uuid4()), "analysis_version": 1,
            "parameters": [{"audit_parameter_id": p, "score": 7, "normalized_score": 0.7,
                            "answer": "yes", "justification": f"{p} scored 7 out of 10"}
                           for p in PARAMETERS],
        }
        made += 4


async def preload(count: int) -> None:
    admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap_servers)
    await admin.start()
    try:
        existing = [t for t in (TOPIC, DLQ) if t in await admin.list_topics()]
        if existing:
            await admin.delete_topics(existing)
            await asyncio.sleep(3)
        await admin.create_topics([NewTopic(TOPIC, 3, 1), NewTopic(DLQ, 1, 1)])
    finally:
        await admin.close()
    producer = AIOKafkaProducer(bootstrap_servers=settings.kafka_bootstrap_servers,
                                linger_ms=50, max_batch_size=262144)
    await producer.start()
    try:
        for key, event in events(count):
            await producer.send(TOPIC, json.dumps(event).encode(), key.encode())
        await producer.flush()
    finally:
        await producer.stop()


def drain(batch: int, count: int) -> None:
    db = client()
    db.command("SYSTEM FLUSH LOGS")
    since = db.command("SELECT now64(6)")
    env = dict(os.environ, CLICKHOUSE_DATABASE=DATABASE, KAFKA_CALL_OUTCOMES_TOPIC=TOPIC,
               KAFKA_CALL_OUTCOMES_DLQ_TOPIC=DLQ, KAFKA_CONSUMER_GROUP=f"scale-{uuid.uuid4().hex[:8]}",
               KAFKA_CONSUMER_MAX_RECORDS=str(batch))
    process = subprocess.Popen(
        [sys.executable, "-c",
         "import asyncio, logging; logging.basicConfig(level=logging.INFO);"
         "from app.services.call_outcome_consumer import consume; asyncio.run(consume())"],
        cwd=ROOT, env=env, stderr=subprocess.PIPE, text=True,
    )
    first = last = None
    batches = done = dead = 0
    try:
        for line in process.stderr:
            match = re.search(r"committed core=(\d+) audit=(\d+) dead=(\d+)", line)
            if not match:
                if "ERROR" in line:
                    print(line.strip()[:200])
                continue
            core, audit, bad = map(int, match.groups())
            events_in_batch = core + audit // len(PARAMETERS) + bad
            last = time.monotonic()
            if first is None:  # start the clock after the first batch: excludes group join
                first, skipped = last, events_in_batch
            batches, done, dead = batches + 1, done + events_in_batch, dead + bad
            if done >= count:
                break
    finally:
        process.terminate()
        process.wait(timeout=30)
    seconds = last - first
    db.command("SYSTEM FLUSH LOGS")
    parts = db.command(
        f"SELECT count() FROM system.part_log WHERE database = '{DATABASE}' AND event_type = 'NewPart' "
        f"AND event_time_microseconds > '{since}'")
    print(f"max_records {batch:>6}: {(done - skipped) / seconds:,.0f} events/s, {done:,} events in "
          f"{seconds:.0f} s, average batch {done // batches:,}, new parts {parts}, dead {dead}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--batches", default="500,5000,20000")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(preload(args.events))
    print(f"preloaded {args.events:,} events", flush=True)
    for batch in map(int, args.batches.split(",")):
        drain(batch, args.events)


if __name__ == "__main__":
    main()
