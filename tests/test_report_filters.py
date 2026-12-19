import pytest
from pydantic import ValidationError

from app.reporting.filters import MAX_CONDITIONS, MAX_CONDITION_VALUES, ReportFilters
from app.reporting.schemas import ReportTemplateCreate, TemplateField


def f(**kw):
    return ReportFilters(**kw)


def cond(field="call_status", values=("answered",)):
    return {"field": field, "op": "in", "values": list(values)}


def test_empty_and_preset_ok():
    assert f().conditions == []
    for p in ("last_day", "last_7_days", "last_30_days"):
        f(date_range={"preset": p})


@pytest.mark.parametrize("dr", [
    {}, {"preset": "forever"}, {"preset": "today"}, {"preset": "last_month"},
    {"preset": "last_day", "from": "2026-01-01", "to": "2026-01-02"},
    {"from": "2026-01-01"}, {"from": "2026-02-01", "to": "2026-01-01"},
    {"from": "2026-01-01", "to": "2027-01-02"},   # 367 days inclusive
    {"start": "2026-01-01", "end": "2026-01-02"},  # old key names
    {"from": "not-a-date", "to": "2026-01-02"}, {"preset": "last_day", "extra": 1},
])
def test_bad_date_range(dr):
    with pytest.raises(ValidationError):
        f(date_range=dr)


def test_absolute_range_cap_boundary():
    f(date_range={"from": "2026-01-01", "to": "2027-01-01"})  # exactly 366 days inclusive


def test_unknown_keys_rejected():
    with pytest.raises(ValidationError):
        f(campaign_id="x")
    with pytest.raises(ValidationError):
        f(conditions=[{**cond(), "extra": 1}])


@pytest.mark.parametrize("c", [
    {"field": "nope", "op": "in", "values": ["a"]},
    {"field": "audit.a-b", "op": "in", "values": ["a"]},
    {"field": "call_status", "op": "eq", "values": ["a"]},
    {"field": "call_status", "op": "in", "values": []},
    {"field": "call_status", "op": "in", "values": [["nested"]]},
])
def test_bad_condition(c):
    with pytest.raises(ValidationError):
        f(conditions=[c])


def test_caps():
    f(conditions=[cond()] * MAX_CONDITIONS)
    with pytest.raises(ValidationError):
        f(conditions=[cond()] * (MAX_CONDITIONS + 1))
    f(conditions=[cond("audit.1", range(MAX_CONDITION_VALUES))])
    with pytest.raises(ValidationError):
        f(conditions=[cond("audit.1", range(MAX_CONDITION_VALUES + 1))])


def make(fields, filters):
    return ReportTemplateCreate(name="T", report_scope="custom", fields=fields,
                                recipients=["a@example.com"], filters=filters)


def test_condition_field_need_not_be_a_report_column():
    cols = [{"source_field": "call_status"}]
    t = make(cols, {"date_range": {"preset": "last_day"},
                    "conditions": [cond("language", ["hi"]), cond("audit.77097", [1, 2])]})
    assert len(t.filters.conditions) == 2


def test_condition_field_must_still_be_a_catalog_field():
    with pytest.raises(ValidationError):
        make([{"source_field": "call_status"}],
             {"date_range": {"preset": "last_day"}, "conditions": [cond("nope", ["x"])]})


def test_default_label_for_fixed_fields_only():
    assert TemplateField(source_field="duration_seconds").display_label == "Duration (seconds)"
    assert TemplateField(source_field="call_id", display_label="Mine").display_label == "Mine"
    with pytest.raises(ValidationError, match="display_label is required"):
        TemplateField(source_field="audit.77097")
    with pytest.raises(ValidationError):
        TemplateField(source_field="lead.city")


def test_call_status_values():
    for v in ("answered", "busy", "no_answer", "failed"):
        f(conditions=[cond(values=[v])])
    f(conditions=[cond(values=["answered", "failed"])])
    for bad in (["COMPLETED"], ["Answered"], ["answered", "ringing"], [1]):
        with pytest.raises(ValidationError, match="call_status values"):
            f(conditions=[cond(values=bad)])
    f(conditions=[cond("audit.77097", ["COMPLETED"])])  # only call_status is restricted


# ---- report_scope rules ---------------------------------------------------------

def scoped(scope, filters, fields=None):
    return ReportTemplateCreate(
        name="T", report_scope=scope, recipients=["a@example.com"], filters=filters,
        fields=fields or [{"source_field": "call_status"}, {"source_field": "campaign_id"}])


@pytest.mark.parametrize("dr", [
    {"preset": "last_day"},
    {"from": "2026-03-05", "to": "2026-03-05"},
])
def test_daily_accepts_one_day_windows(dr):
    scoped("daily", {"date_range": dr})


@pytest.mark.parametrize("filters", [
    None, {}, {"conditions": [cond()]},
    {"date_range": {"preset": "last_7_days"}},
    {"date_range": {"from": "2026-03-05", "to": "2026-03-06"}},
])
def test_daily_rejects_everything_else(filters):
    with pytest.raises(ValidationError, match="one-day"):
        scoped("daily", filters)


def test_campaign_needs_campaign_id_condition():
    scoped("campaign", {"conditions": [cond("campaign_id", ["c1"])]})
    for filters in (None, {}, {"date_range": {"preset": "last_day"}}, {"conditions": [cond()]}):
        with pytest.raises(ValidationError, match="campaign_id"):
            scoped("campaign", filters)


def test_campaign_scope_does_not_need_campaign_id_as_a_column():
    scoped("campaign", {"conditions": [cond("campaign_id", ["c1"])]},
           fields=[{"source_field": "call_status"}])


def test_custom_needs_date_range():
    scoped("custom", {"date_range": {"preset": "last_30_days"}})
    scoped("custom", {"date_range": {"from": "2026-01-01", "to": "2026-12-31"}})
    for filters in (None, {}, {"conditions": [cond()]}):
        with pytest.raises(ValidationError, match="date_range"):
            scoped("custom", filters)
