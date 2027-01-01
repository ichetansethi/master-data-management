"""Report worker: ``arq app.worker.WorkerSettings``."""
import uuid

from arq import Retry, cron
from arq.connections import RedisSettings

from app.config import settings
from app.services.report_runner import fire_due_schedules, process_run, unfinished_run_ids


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


class WorkerSettings:
    functions = [run_report]
    cron_jobs = [cron(tick, second=set(range(0, 60, 10)), run_at_startup=True)]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = settings.report_worker_concurrency + 1  # + the tick
    # Generation stops itself at report_timeout_seconds; this also allows for delivery.
    job_timeout = settings.report_timeout_seconds * 2
    max_tries = settings.report_max_retries + 5  # report_runs.retry_count is the real limit
    keep_result = 0  # frees the job id as soon as a job ends
