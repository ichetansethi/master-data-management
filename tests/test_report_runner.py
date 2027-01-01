"""Run state transitions, with the database, ClickHouse and delivery faked."""
import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import audit_actions
from app.models.report_run import ReportRunStatus as Status
from app.services import report_runner
from app.services.report_delivery import DeliveryError


class Session:
    def __init__(self, run):
        self.run, self.audits = run, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.run)

    def add(self, obj):
        self.audits.append(obj.action)

    async def commit(self):
        pass

    rollback = commit

    async def refresh(self, _obj):
        pass


@pytest.fixture
def env(monkeypatch):
    run = SimpleNamespace(
        id=uuid.uuid4(), org_id=1234567890, status=Status.PENDING, retry_count=0,
        delivered_at=None, generated_at=None, error_message=None, scheduled_for=None,
        created_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        template_snapshot={"name": "R", "delivery_method": "email", "recipients": ["a@example.com"]},
    )
    db = Session(run)
    sent, errors = [], []

    async def send(*args):
        if errors:
            raise errors[0]
        sent.append(args)

    monkeypatch.setattr(report_runner, "AsyncSessionLocal_app", lambda: db)
    monkeypatch.setattr(report_runner, "_generate", lambda *a: ("file", 3))
    monkeypatch.setattr(report_runner, "send_email", send)
    return SimpleNamespace(run=run, db=db, sent=sent, errors=errors,
                           go=lambda: asyncio.run(report_runner.process_run(run.id)))


def test_success_then_a_repeat_job_sends_nothing(env):
    assert env.go() is None and env.run.status is Status.SUCCESS
    env.go()
    assert len(env.sent) == 1 and env.db.audits == [audit_actions.REPORT_DELIVERED]


def test_retries_with_backoff_then_dead_letters(env):
    env.errors.append(ConnectionError("smtp down: secret"))
    delays = [env.go() for _ in range(4)]
    assert [d and d.total_seconds() for d in delays] == [60, 120, 240, None]
    assert env.run.status is Status.FAILED and env.run.retry_count == 3
    assert env.run.error_message == "Report attempt failed (ConnectionError)."
    assert env.db.audits == [audit_actions.REPORT_FAILED]


def test_permanent_error_is_not_retried(env):
    env.errors.append(DeliveryError("too large"))
    assert env.go() is None
    assert (env.run.status, env.run.retry_count, env.run.error_message) == (Status.FAILED, 0, "too large")


def test_crashed_attempts_count_towards_the_limit(env):
    env.run.status, env.run.retry_count = Status.RUNNING, 3
    env.go()
    assert env.run.status is Status.FAILED and env.sent == []


def test_already_delivered_is_not_resent(env):
    env.run.status, env.run.delivered_at = Status.RUNNING, datetime.now(timezone.utc)
    env.go()
    assert env.run.status is Status.SUCCESS and env.sent == []
