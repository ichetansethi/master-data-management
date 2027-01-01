from datetime import datetime, timezone

import pytest

from app.reporting.query_engine import build_report_query, report_window

UTC = timezone.utc
AS_OF = datetime(2027, 1, 1, 20, 0, tzinfo=UTC)  # already 2 January in India


def snapshot(fields=("call_id",), filters=None, tz="Asia/Kolkata"):
    return {"timezone": tz, "filters": filters,
            "fields": [{"source_field": f, "display_label": f.upper()} for f in fields]}


def test_presets_are_full_local_days_before_as_of():
    assert report_window({"preset": "last_day"}, "Asia/Kolkata", AS_OF) == (
        datetime(2026, 12, 31, 18, 30, tzinfo=UTC), datetime(2027, 1, 1, 18, 30, tzinfo=UTC))
    start, end = report_window({"preset": "last_7_days"}, "UTC", AS_OF)
    assert (start, end) == (datetime(2026, 12, 25, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))


def test_absolute_range_across_dst_is_inclusive():
    start, end = report_window({"from": "2026-03-08", "to": "2026-03-08"}, "America/New_York", AS_OF)
    assert (end - start).total_seconds() == 23 * 3600


def test_values_are_bound_and_labels_stay_out_of_sql():
    value = "x' OR 1=1 --"
    q = build_report_query(
        snapshot(("call_id", "lead.loan_type", "audit.77"),
                 {"conditions": [{"field": "campaign_id", "op": "in", "values": [value]}]}),
        1234567890, AS_OF)
    assert value not in q.sql and "1234567890" not in q.sql and "LEAD" not in q.sql
    assert q.parameters["v0"] == [value] and q.parameters["audit0"] == "77"
    assert q.headers == ["CALL_ID", "LEAD.LOAN_TYPE", "AUDIT.77"]


@pytest.mark.parametrize("field,value", [
    ("duration_seconds", "long"), ("duration_seconds", 1.5), ("duration_seconds", True),
    ("call_started_at", "2026-01-01T00:00:00")])
def test_mistyped_condition_values_are_rejected(field, value):
    with pytest.raises(ValueError):
        build_report_query(
            snapshot(filters={"conditions": [{"field": field, "op": "in", "values": [value]}]}),
            1234567890, AS_OF)


def test_unknown_or_hostile_field_is_rejected():
    for bad in ("nope", "lead.a`b"):
        with pytest.raises(ValueError):
            build_report_query(snapshot((bad,)), 1234567890, AS_OF)
