import csv
import io
import zipfile
from datetime import datetime

import pytest

from app.reporting.file_writer import report_filename, write_report


def write(tmp_path, fmt="csv", zipped=False, rows=(), **kw):
    return write_report(tmp_path, filename=f"r.{fmt}", export_format=fmt, package_as_zip=zipped,
                        headers=["=Name", "When"], blocks=[list(rows)],
                        timezone_name="Asia/Kolkata", **kw)


def test_csv_uses_local_time_and_neutralises_formulas(tmp_path):
    path, count = write(tmp_path, rows=[("=cmd()", datetime(2027, 1, 1, 10)), ("-5", None)])
    got = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    assert count == 2
    assert got == [["'=Name", "When"], ["'=cmd()", "2027-01-01 15:30:00+05:30"], ["-5", ""]]


def test_unsupported_format_writes_nothing(tmp_path):
    with pytest.raises(ValueError, match="unsupported export format"):
        write(tmp_path, "xlsx", rows=[("a", None)])
    assert list(tmp_path.iterdir()) == []


def test_zip_replaces_the_plain_file(tmp_path):
    path, _ = write(tmp_path, zipped=True, rows=[("a", None)])
    assert zipfile.ZipFile(path).namelist() == ["r.csv"]
    assert [p.name for p in tmp_path.iterdir()] == ["r.zip"]


def test_timeout_and_filename(tmp_path):
    with pytest.raises(TimeoutError):
        write(tmp_path, rows=[("a", None)], deadline=0)
    assert report_filename("../Daily: calls", "2027-01-01", "csv") == "Daily_calls_2027-01-01.csv"
