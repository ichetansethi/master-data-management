"""Write report rows to CSV or XLSX, optionally zipped, without holding them in memory."""
import csv
import re
import time
import zipfile
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

XLSX_MAX_ROWS = 1_048_576  # per sheet, including the header
XLSX_MAX_CELL = 32_767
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


def _write_xlsx(path: Path, headers, rows) -> int:
    book = Workbook(write_only=True)
    sheet = None
    count = used = 0

    def cell(value):
        if isinstance(value, datetime):
            return value.replace(tzinfo=None)  # Excel has no timezones
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)[:XLSX_MAX_CELL]
            if value.startswith("="):  # keep it as text, not a formula
                text = WriteOnlyCell(sheet, value=value)
                text.data_type = "s"
                return text
        return value

    def new_sheet():
        nonlocal sheet, used
        sheet = book.create_sheet(f"Report {len(book.sheetnames) + 1}")
        sheet.append([cell(h) for h in headers])
        used = 1

    new_sheet()
    for row in rows:
        if used >= XLSX_MAX_ROWS:
            new_sheet()
        sheet.append([cell(v) for v in row])
        used += 1
        count += 1
    book.save(path)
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
    path = directory / filename
    rows = _checked(blocks, ZoneInfo(timezone_name), deadline)
    writer = _write_xlsx if export_format == "xlsx" else _write_csv
    count = writer(path, headers, rows)
    if not package_as_zip:
        return path, count
    archive = path.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(path, path.name)
    path.unlink()
    return archive, count
