"""Cron parsing for report schedules (5 fields: minute hour day month weekday)."""
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from cronsim import CronSim, CronSimError

MAX_CRON_LENGTH = 100  # report_schedules.cron_expression
# Enforced by requiring a single minute value. A shorter minimum would instead
# need fire times compared over a long horizon.
MIN_INTERVAL_HOURS = 1


def next_run_at(expression: str, timezone_name: str, after: datetime | None = None) -> datetime:
    """First fire time strictly after ``after``, evaluated in the timezone, returned in UTC."""
    after = after or datetime.now(timezone.utc)
    try:
        fire = next(CronSim(expression, after.astimezone(ZoneInfo(timezone_name))))
    except (CronSimError, StopIteration):
        raise ValueError(f"invalid cron expression: {expression!r}") from None
    return fire.astimezone(timezone.utc)


def check_cron(expression: str) -> str:
    """Normalise whitespace and reject anything that isn't a 5-field expression that can fire."""
    parts = expression.split()
    normalised = " ".join(parts)
    # cronsim also accepts a leading seconds field; reports don't need it.
    if len(parts) != 5 or len(normalised) > MAX_CRON_LENGTH:
        raise ValueError(
            f"cron expression must have 5 fields and at most {MAX_CRON_LENGTH} characters"
        )
    if not re.fullmatch(r"[0-9]{1,2}", parts[0]):
        raise ValueError(
            f"schedules can run at most once every {MIN_INTERVAL_HOURS} hour: "
            "the minute field must be a single number"
        )
    next_run_at(normalised, "UTC")
    return normalised
