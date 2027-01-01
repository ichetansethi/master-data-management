"""Run state transitions, with the database, ClickHouse and delivery faked."""
import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from clickhouse_connect.driver.exceptions import DatabaseError, StreamFailureError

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


def _raising(exc):
    def generate(*_args):
        raise exc
    return generate


def test_oversized_report_fails_without_retry(env, monkeypatch):
    monkeypatch.setattr(report_runner, "_generate", _raising(report_runner.ReportTooLargeError()))
    assert env.go() is None
    assert (env.run.status, env.run.retry_count) == (Status.FAILED, 0)
    assert env.run.error_message == "Report is too large to generate; narrow the date range or filters."
    assert env.db.audits == [audit_actions.REPORT_FAILED] and env.sent == []


def test_other_generation_errors_are_retried(env, monkeypatch):
    monkeypatch.setattr(report_runner, "_generate", _raising(RuntimeError("boom")))
    assert env.go() is not None
    assert (env.run.status, env.run.retry_count) == (Status.RETRYING, 1)


def test_query_is_capped_in_memory_and_time(monkeypatch, tmp_path):
    client = MagicMock()
    client.query_row_block_stream.return_value.__enter__.return_value = [[["c1"]]]
    monkeypatch.setattr(report_runner.clickhouse_connect, "get_client", lambda **_: client)
    snapshot = {"name": "R", "timezone": "UTC", "filters": None, "export_format": "csv",
                "package_as_zip": False, "fields": [{"source_field": "call_id", "display_label": "Call"}]}
    report_runner._generate(uuid.uuid4(), 1234567890, snapshot, datetime.now(timezone.utc), tmp_path)
    assert client.query_row_block_stream.call_args.kwargs["settings"] == {
        "max_memory_usage": report_runner.settings.clickhouse_report_max_memory_mb * 1024 * 1024,
        "max_execution_time": report_runner.settings.report_timeout_seconds,
    }


@pytest.mark.parametrize("error,expected", [
    (DatabaseError("Code: 241. DB::Exception: Query memory limit exceeded"),
     report_runner.ReportTooLargeError),
    (StreamFailureError("Code: 241. DB::Exception: Query memory limit exceeded"),
     report_runner.ReportTooLargeError),
    (DatabaseError("Code: 241. DB::Exception: (total) memory limit exceeded"), DatabaseError),
    (DatabaseError("Code: 60. DB::Exception: Unknown table"), DatabaseError),
])
def test_only_the_per_query_memory_limit_is_permanent(monkeypatch, tmp_path, error, expected):
    client = MagicMock()
    client.query_row_block_stream.side_effect = error
    monkeypatch.setattr(report_runner.clickhouse_connect, "get_client", lambda **_: client)
    snapshot = {"name": "R", "timezone": "UTC", "filters": None, "export_format": "csv",
                "package_as_zip": False, "fields": [{"source_field": "call_id", "display_label": "Call"}]}
    with pytest.raises(expected):
        report_runner._generate(uuid.uuid4(), 1234567890, snapshot, datetime.now(timezone.utc), tmp_path)
