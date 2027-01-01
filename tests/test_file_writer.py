import csv
import io
import zipfile
from datetime import datetime

import pytest
from openpyxl import load_workbook

from app.reporting import file_writer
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


def test_xlsx_splits_sheets_and_keeps_formulas_as_text(tmp_path, monkeypatch):
    monkeypatch.setattr(file_writer, "XLSX_MAX_ROWS", 3)  # header + 2 rows
    path, count = write(tmp_path, "xlsx", rows=[("=1+1", datetime(2027, 1, 1, 10)),
                                                ("b\x00", None), ("c", None)])
    book = load_workbook(path)
    assert count == 3 and book.sheetnames == ["Report 1", "Report 2"]
    first, second = book.worksheets
    assert (first["A2"].value, first["A2"].data_type) == ("=1+1", "s")
    assert first["B2"].value == datetime(2027, 1, 1, 15, 30) and first["A3"].value == "b"
    assert [r[0] for r in second.iter_rows(values_only=True)] == ["=Name", "c"]


def test_zip_replaces_the_plain_file(tmp_path):
    path, _ = write(tmp_path, zipped=True, rows=[("a", None)])
    assert zipfile.ZipFile(path).namelist() == ["r.csv"]
    assert [p.name for p in tmp_path.iterdir()] == ["r.zip"]


def test_timeout_and_filename(tmp_path):
    with pytest.raises(TimeoutError):
        write(tmp_path, rows=[("a", None)], deadline=0)
    assert report_filename("../Daily: calls", "2027-01-01", "csv") == "Daily_calls_2027-01-01.csv"
