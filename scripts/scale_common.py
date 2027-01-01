"""Shared by the scale-test scripts. Everything lives in its own ClickHouse database."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import clickhouse_connect

from app.config import settings

DATABASE = "call_reporting_scale"
TOTAL_CALLS = 100_000_000
BASE_ORG = 2_000_000_000
# Rows a last_30_days report should return for the measured orgs.
REPORT_SIZES = [10_000, 100_000, 500_000, 1_600_000, 5_000_000]
SMALL_ORGS = 45


def org_sizes(scale: float = 1.0) -> dict[int, int]:
    """org id -> calls over 12 months. The first five orgs are the measured ones."""
    sizes = [size * 365 // 30 for size in REPORT_SIZES]
    sizes += [(TOTAL_CALLS - sum(sizes)) // SMALL_ORGS] * SMALL_ORGS
    return {BASE_ORG + i: int(n * scale) for i, n in enumerate(sizes)}


def client(database: str | None = DATABASE):
    return clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password,
        send_receive_timeout=3600,
        **({"database": database} if database else {}),
    )


def snapshot(columns: str, **extra) -> dict:
    """A template snapshot: ``columns`` is plain, lead, audit or both."""
    fields = ["call_id", "customer_id", "call_status", "duration_seconds", "call_started_at"]
    if columns in ("lead", "both"):
        fields += ["lead.city", "lead.loan_type"]
    if columns in ("audit", "both"):
        fields += ["audit.greeting", "audit.closing"]
    return {
        "name": "scale",
        "timezone": "Asia/Kolkata",
        "filters": {"date_range": {"preset": "last_30_days"}},
        "fields": [{"source_field": f, "display_label": f} for f in fields],
        **extra,
    }
