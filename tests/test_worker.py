import asyncio

from app import worker
from app.config import settings


def test_every_job_slot_is_a_report():
    assert worker.WorkerSettings.max_jobs == settings.report_worker_concurrency
    assert not getattr(worker.WorkerSettings, "cron_jobs", None)


def test_ticker_survives_errors_and_stops_on_shutdown(monkeypatch):
    calls = []

    async def tick(_ctx):
        calls.append(1)
        raise ConnectionError("database down")

    monkeypatch.setattr(worker, "tick", tick)
    monkeypatch.setattr(worker, "TICK_SECONDS", 0)

    async def go():
        ctx = {}
        await worker.startup(ctx)
        for _ in range(20):
            await asyncio.sleep(0)
        await worker.shutdown(ctx)
        await asyncio.sleep(0)
        assert ctx["ticker"].cancelled()

    asyncio.run(go())
    assert len(calls) > 1
