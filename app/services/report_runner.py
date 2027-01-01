"""Fire due schedules and execute report runs. report_runs is the source of truth;
the arq queue only says which run to look at next."""
import asyncio
import logging
import re
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import clickhouse_connect
from clickhouse_connect.driver.exceptions import DatabaseError
from sqlalchemy import select

from app import audit_actions
from app.config import settings
from app.database_app import AsyncSessionLocal_app
from app.models import clients, roles, users  # noqa: F401  (foreign key targets)
from app.models.audit_log import AuditLog
from app.models.report_run import ReportRun, ReportRunStatus
from app.models.report_schedule import ReportSchedule
from app.models.report_template import ReportTemplate
from app.reporting.cron import next_run_at
from app.reporting.file_writer import report_filename, write_report
from app.reporting.query_engine import build_report_query
from app.reporting.runs import snapshot_of
from app.services.report_delivery import DeliveryError, send_email, upload_to_connector

logger = logging.getLogger(__name__)

RETRY_BASE_SECONDS = 60
BATCH = 500
UNFINISHED = (ReportRunStatus.PENDING, ReportRunStatus.RUNNING, ReportRunStatus.RETRYING)
_OUT_OF_MEMORY = re.compile(r"\b241\b|MEMORY_LIMIT_EXCEEDED")


class ReportTooLargeError(Exception):
    """This report's query went over its own memory cap."""


def _audit(run: ReportRun, action: str, meta: dict | None = None) -> AuditLog:
    return AuditLog(
        org_id=run.org_id,
        action=action,
        resource_type="report_run",
        resource_id=run.id,
        event_metadata=meta,
    )


async def fire_due_schedules(now: datetime | None = None) -> int:
    """Create a pending run for every due schedule.

    After downtime a schedule gets one catch-up run, not one per missed time.
    Row locks and the (schedule, scheduled_for) unique index stop double firing.
    """
    now = now or datetime.now(timezone.utc)
    async with AsyncSessionLocal_app() as db:
        due = (
            await db.execute(
                select(ReportSchedule, ReportTemplate)
                .join(ReportTemplate, ReportTemplate.id == ReportSchedule.report_template_id)
                .where(ReportSchedule.is_active, ReportSchedule.next_run_at <= now)
                .order_by(ReportSchedule.next_run_at)
                .limit(BATCH)
                .with_for_update(of=ReportSchedule, skip_locked=True)
            )
        ).all()
        created = 0
        for schedule, template in due:
            fire_time = schedule.next_run_at
            try:
                schedule.next_run_at = next_run_at(schedule.cron_expression, template.timezone, now)
            except Exception:
                logger.exception("schedule %s can't be advanced; deactivating", schedule.id)
                schedule.is_active, schedule.next_run_at = False, None
                continue
            if not template.is_active or template.org_id != schedule.org_id:
                continue
            run = ReportRun(
                id=uuid.uuid4(),
                org_id=schedule.org_id,
                report_template_id=template.id,
                report_schedule_id=schedule.id,
                scheduled_for=fire_time,
                status=ReportRunStatus.PENDING,
                retry_count=0,
                template_snapshot=snapshot_of(template),
            )
            schedule.last_run_at = now
            db.add(run)
            db.add(_audit(run, audit_actions.REPORT_TRIGGERED, {"report_schedule_id": str(schedule.id)}))
            created += 1
        await db.commit()
    return created


async def unfinished_run_ids() -> list[uuid.UUID]:
    async with AsyncSessionLocal_app() as db:
        query = (
            select(ReportRun.id)
            .where(ReportRun.status.in_(UNFINISHED))
            .order_by(ReportRun.created_at)
            .limit(BATCH)
        )
        return list((await db.execute(query)).scalars().all())


def _generate(run_id: uuid.UUID, org_id: int, snapshot: dict, as_of: datetime, directory: Path):
    """Blocking: stream rows from ClickHouse into the report file."""
    query = build_report_query(snapshot, org_id, as_of)
    day = as_of.astimezone(ZoneInfo(snapshot["timezone"])).date().isoformat()
    client = clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password,
        database=settings.clickhouse_database,
    )
    try:
        # The error can arrive mid-stream, so the try covers the file writing too.
        with client.query_row_block_stream(
            query.sql,
            parameters=query.parameters,
            settings={
                "max_memory_usage": settings.clickhouse_report_max_memory_mb * 1024 * 1024,
                "max_execution_time": settings.report_timeout_seconds,
            },
        ) as stream:
            return write_report(
                directory,
                filename=report_filename(snapshot["name"], day, snapshot["export_format"]),
                export_format=snapshot["export_format"],
                package_as_zip=snapshot["package_as_zip"],
                headers=query.headers,
                blocks=stream,
                timezone_name=snapshot["timezone"],
                deadline=time.monotonic() + settings.report_timeout_seconds,
            )
    except DatabaseError as exc:
        # "(total)" means the whole server was out of memory, often because of
        # other queries, so that one is retried like any other failure.
        if _OUT_OF_MEMORY.search(str(exc)) and "(total)" not in str(exc):
            raise ReportTooLargeError from exc
        raise
    finally:
        client.close()


async def _fail(db, run: ReportRun, message: str) -> None:
    """The dead letter: the run stays as ``failed`` with an audit entry and is not retried."""
    run.status = ReportRunStatus.FAILED
    run.error_message = message
    db.add(_audit(run, audit_actions.REPORT_FAILED, {"error": message}))
    await db.commit()
    logger.error("run %s failed permanently: %s", run.id, message)


async def process_run(run_id: uuid.UUID) -> timedelta | None:
    """Make one attempt. Returns how long to wait when it should be retried."""
    async with AsyncSessionLocal_app() as db:
        run = (
            await db.execute(select(ReportRun).where(ReportRun.id == run_id).with_for_update())
        ).scalar_one_or_none()
        if run is None or run.status not in UNFINISHED:
            return None
        if run.delivered_at is not None:  # sent, but the last attempt died before saying so
            run.status = ReportRunStatus.SUCCESS
            await db.commit()
            return None
        if run.status is ReportRunStatus.RUNNING:  # the previous worker died mid-attempt
            if run.retry_count >= settings.report_max_retries:
                await _fail(db, run, "Report worker stopped repeatedly while running this report.")
                return None
            run.retry_count += 1
        run.status = ReportRunStatus.RUNNING
        await db.commit()

        snapshot = run.template_snapshot
        try:
            with tempfile.TemporaryDirectory(prefix="report-") as tmp:
                path, rows = await asyncio.to_thread(
                    _generate, run.id, run.org_id, snapshot,
                    run.scheduled_for or run.created_at, Path(tmp),
                )
                run.generated_at = datetime.now(timezone.utc)
                if snapshot["delivery_method"] == "s3":
                    run.file_s3_key = await upload_to_connector(
                        db, run.org_id, uuid.UUID(snapshot["delivery_connector_id"]), run.id, path
                    )
                else:
                    await send_email(
                        path, snapshot["recipients"], f"Report: {snapshot['name']}",
                        f"Attached is the report '{snapshot['name']}' ({rows} rows).",
                    )
        except ReportTooLargeError:
            logger.exception("run %s ran out of ClickHouse memory", run_id)
            await _fail(db, run, "Report is too large to generate; narrow the date range or filters.")
            return None
        except DeliveryError as exc:
            await _fail(db, run, str(exc))
            return None
        except Exception as exc:
            logger.exception("run %s attempt failed", run_id)
            # Full details stay in the log; the stored message is generic.
            message = f"Report attempt failed ({type(exc).__name__})."
            await db.rollback()
            await db.refresh(run)
            if run.retry_count >= settings.report_max_retries:
                await _fail(db, run, message)
                return None
            run.retry_count += 1
            run.status = ReportRunStatus.RETRYING
            run.error_message = message
            await db.commit()
            return timedelta(seconds=RETRY_BASE_SECONDS * 2 ** (run.retry_count - 1))

        run.delivered_at = datetime.now(timezone.utc)
        run.status = ReportRunStatus.SUCCESS
        run.error_message = None
        db.add(_audit(run, audit_actions.REPORT_DELIVERED,
                      {"rows": rows, "method": snapshot["delivery_method"]}))
        await db.commit()
        return None
