import uuid

import pytest
from pydantic import ValidationError

from app.reporting.schemas import ReportTemplateCreate, ReportTemplateUpdate


def make(**over):
    data = {
        "name": "Daily",
        "report_scope": "custom",
        "filters": {"date_range": {"preset": "last_7_days"}},
        "fields": [{"source_field": "call_status", "display_label": "Status"}],
        "recipients": ["a@example.com"],
    }
    data.update(over)
    return ReportTemplateCreate(**data)


def test_defaults():
    t = make()
    assert (t.export_format.value, t.package_as_zip, t.delivery_method.value, t.timezone) == (
        "csv", True, "email", "UTC")


def test_email_needs_recipient():
    with pytest.raises(ValidationError):
        make(recipients=[])


def test_s3_needs_connector_not_recipients():
    with pytest.raises(ValidationError):
        make(delivery_method="s3", recipients=[])
    t = make(delivery_method="s3", recipients=[], delivery_connector_id=str(uuid.uuid4()))
    assert t.delivery_method.value == "s3"


@pytest.mark.parametrize("bad", ["Mars/Base", "", "../etc/passwd", "IST"])
def test_bad_timezone(bad):
    with pytest.raises(ValidationError):
        make(timezone=bad)


def test_good_timezone():
    assert make(timezone="Asia/Kolkata").timezone == "Asia/Kolkata"


@pytest.mark.parametrize("bad", ["nope", "a@b", "a b@c.com", "@c.com"])
def test_bad_email(bad):
    with pytest.raises(ValidationError):
        make(recipients=[bad])


@pytest.mark.parametrize("src", ["audit.a-b", "nope", "audit."])
def test_bad_source_field(src):
    with pytest.raises(ValidationError):
        make(fields=[{"source_field": src, "display_label": "x"}])


def test_good_dynamic_source_field():
    make(fields=[{"source_field": "audit.77097", "display_label": "Greeting"}])


def test_fields_required_and_enums():
    with pytest.raises(ValidationError):
        make(fields=[])
    with pytest.raises(ValidationError):
        make(export_format="pdf")
    with pytest.raises(ValidationError):
        make(delivery_method="sftp")


def test_update_is_partial_and_validates():
    assert ReportTemplateUpdate().model_dump(exclude_unset=True) == {}
    with pytest.raises(ValidationError):
        ReportTemplateUpdate(timezone="Mars/Base")


def test_recipients_deduped_case_insensitively_keeping_first():
    t = make(recipients=["A@Example.com", "b@example.com", "a@example.com"])
    assert t.recipients == ["A@example.com", "b@example.com"]


def test_recipients_cap():
    ok = [f"u{i}@example.com" for i in range(10_000)]
    assert len(make(recipients=ok).recipients) == 10_000
    with pytest.raises(ValidationError):
        make(recipients=ok + ["extra@example.com"])


def test_duplicate_source_field_rejected():
    f = {"source_field": "call_id", "display_label": "x"}
    with pytest.raises(ValidationError, match="duplicate source_field"):
        make(fields=[f, {**f, "display_label": "y"}])
    with pytest.raises(ValidationError):
        ReportTemplateUpdate(fields=[f, f])


def test_fields_cap():
    many = [{"source_field": f"audit.{i}", "display_label": "x"} for i in range(100)]
    assert len(make(fields=many).fields) == 100
    with pytest.raises(ValidationError):
        make(fields=many + [{"source_field": "audit.100", "display_label": "x"}])


def test_update_recipients_deduped():
    u = ReportTemplateUpdate(recipients=["a@example.com", "A@example.com"])
    assert u.recipients == ["a@example.com"]


def test_read_model_has_no_catalog_check():
    from app.reporting.schemas import TemplateFieldRead
    # A field that was removed from the catalog must still load for output.
    assert TemplateFieldRead(source_field="long_gone", display_label="Old").source_field == "long_gone"


def test_timezone_data_available():
    from zoneinfo import available_timezones
    assert "UTC" in available_timezones() and "Asia/Kolkata" in available_timezones()
