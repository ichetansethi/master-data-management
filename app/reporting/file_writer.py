"""Write report rows to CSV, optionally zipped, without holding them in memory."""
import csv
import re
import time
import zipfile
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def report_filename(name: str, day: str, extension: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:80] or "report"
    return f"{stem}_{day}.{extension}"


def _csv_safe(value):
    """Stop spreadsheet apps running data (lead values, answers) as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        try:
            float(value)  # "-5" or a +91 phone number is just a number
        except ValueError:
            return "'" + value
    return value


def _localise(value, tz: ZoneInfo):
    if isinstance(value, datetime):
        if value.tzinfo is None:  # ClickHouse returns UTC without tzinfo
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(tz)
    return value


def _checked(blocks: Iterable, tz: ZoneInfo, deadline: float | None):
    for block in blocks:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("report generation timed out")
        for row in block:
            yield [_localise(value, tz) for value in row]


def _write_csv(path: Path, headers, rows) -> int:
    count = 0
    # utf-8-sig so Excel reads Indian-language text correctly.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow([_csv_safe(h) for h in headers])
        for row in rows:
            writer.writerow([_csv_safe(v) for v in row])
            count += 1
    return count


def write_report(
    directory: Path,
    *,
    filename: str,
    export_format: str,
    package_as_zip: bool,
    headers: list[str],
    blocks: Iterable,
    timezone_name: str,
    deadline: float | None = None,
) -> tuple[Path, int]:
    """``blocks`` yields lists of rows. Returns the file to deliver and its row count."""
    if export_format != "csv":  # e.g. a run snapshotted before XLSX was dropped
        raise ValueError(f"unsupported export format: {export_format!r}")
    path = directory / filename
    rows = _checked(blocks, ZoneInfo(timezone_name), deadline)
    count = _write_csv(path, headers, rows)
    if not package_as_zip:
        return path, count
    archive = path.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(path, path.name)
    path.unlink()
    return archive, count
