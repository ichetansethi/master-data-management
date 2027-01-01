"""Report worker: ``arq app.worker.WorkerSettings``."""
import asyncio
import logging
import uuid

from arq import Retry
from arq.connections import RedisSettings

from app.config import settings
from app.services.report_runner import fire_due_schedules, process_run, unfinished_run_ids

logger = logging.getLogger(__name__)

TICK_SECONDS = 10


async def run_report(ctx, run_id: str) -> None:
    delay = await process_run(uuid.UUID(run_id))
    if delay is not None:
        raise Retry(defer=delay)


async def tick(ctx) -> None:
    """Fire due schedules, then queue every unfinished run.

    The job id makes queueing a run that is already queued or running a no-op,
    so this also picks up API-triggered runs and anything lost with Redis.
    """
    await fire_due_schedules()
    for run_id in await unfinished_run_ids():
        await ctx["redis"].enqueue_job("run_report", str(run_id), _job_id=f"report-run:{run_id}")


async def _tick_forever(ctx) -> None:
    while True:
        try:
            await tick(ctx)
        except Exception:
            logger.exception("tick failed")
        await asyncio.sleep(TICK_SECONDS)


# The tick runs beside arq's job slots, so every slot is a report and a long
# report can't delay schedules. Several workers ticking at once is safe.
async def startup(ctx) -> None:
    ctx["ticker"] = asyncio.create_task(_tick_forever(ctx))


async def shutdown(ctx) -> None:
    ctx["ticker"].cancel()


class WorkerSettings:
    functions = [run_report]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = settings.report_worker_concurrency  # reports at once, per worker
    # Generation stops itself at report_timeout_seconds; this also allows for delivery.
    job_timeout = settings.report_timeout_seconds * 2
    max_tries = settings.report_max_retries + 5  # report_runs.retry_count is the real limit
    keep_result = 0  # frees the job id as soon as a job ends
