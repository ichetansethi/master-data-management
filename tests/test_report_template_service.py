import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.models.connector import ConnectorType
from app.models.report_template import ReportDeliveryMethod, ReportScope
from app.reporting.schemas import ReportTemplateCreate, ReportTemplateUpdate
from app.reporting.template_service import (
    InvalidDeliveryConnectorError,
    InvalidTemplateUpdateError,
    create_template,
    update_template,
    validate_delivery_connector,
)

ORG = 1234567890


class FakeDB:
    """Stands in for AsyncSession; returns `connector` for any select."""

    def __init__(self, connector=None):
        self.connector = connector
        self.added = []

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.connector)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def connector(type=ConnectorType.S3, is_active=True):
    return SimpleNamespace(type=type, is_active=is_active)


def run(coro):
    return asyncio.run(coro)


def test_connector_none_is_ok():
    run(validate_delivery_connector(FakeDB(), ORG, None))


def test_connector_missing_or_other_org():
    # The query filters on org_id, so another org's connector looks missing.
    with pytest.raises(InvalidDeliveryConnectorError, match="does not match"):
        run(validate_delivery_connector(FakeDB(None), ORG, uuid.uuid4()))


def test_connector_wrong_type_or_inactive():
    with pytest.raises(InvalidDeliveryConnectorError, match="S3"):
        run(validate_delivery_connector(FakeDB(connector(ConnectorType.CSV)), ORG, uuid.uuid4()))
    with pytest.raises(InvalidDeliveryConnectorError, match="inactive"):
        run(validate_delivery_connector(FakeDB(connector(is_active=False)), ORG, uuid.uuid4()))


def test_connector_ok():
    run(validate_delivery_connector(FakeDB(connector()), ORG, uuid.uuid4()))


def _create_payload(**over):
    d = {
        "name": "T", "report_scope": "custom", "filters": {"date_range": {"preset": "last_7_days"}},
        "fields": [{"source_field": "call_id", "display_label": "Call"}],
        "recipients": ["a@example.com"],
    }
    d.update(over)
    return ReportTemplateCreate(**d)


def test_create_checks_connector_and_builds_row():
    cid = uuid.uuid4()
    payload = _create_payload(delivery_method="s3", delivery_connector_id=cid)
    with pytest.raises(InvalidDeliveryConnectorError):
        run(create_template(FakeDB(None), ORG, None, payload))
    db = FakeDB(connector())
    t = run(create_template(db, ORG, None, payload))
    assert db.added == [t] and t.org_id == ORG and t.delivery_connector_id == cid
    assert t.fields == [{"source_field": "call_id", "display_label": "Call", "format": None}]


def _stored(**over):
    d = dict(org_id=ORG, delivery_method=ReportDeliveryMethod.S3, recipients=[],
             delivery_connector_id=uuid.uuid4(), timezone="UTC", name="T",
             fields=[{"source_field": "call_status", "display_label": "Call Status", "format": None}],
             report_scope=ReportScope.CUSTOM,
             filters={"date_range": {"preset": "last_7_days"}})
    d.update(over)
    return SimpleNamespace(**d)


def test_update_omitted_connector_is_kept():
    t = _stored()
    keep = t.delivery_connector_id
    run(update_template(FakeDB(), t, ReportTemplateUpdate(name="New")))
    assert t.name == "New" and t.delivery_connector_id == keep


def test_update_explicit_null_clears_connector_but_rule_still_applies():
    t = _stored()
    # s3 with the connector cleared violates the delivery rule.
    with pytest.raises(ValueError, match="delivery_connector_id is required"):
        run(update_template(FakeDB(), t, ReportTemplateUpdate(delivery_connector_id=None)))
    # Switching to email with a recipient at the same time makes clearing valid.
    run(update_template(FakeDB(), t, ReportTemplateUpdate(
        delivery_method="email", recipients=["a@example.com"], delivery_connector_id=None)))
    assert t.delivery_connector_id is None


def test_update_rejects_null_for_required_columns():
    with pytest.raises(ValueError, match="name cannot be null"):
        run(update_template(FakeDB(), _stored(), ReportTemplateUpdate(name=None)))


def test_update_validates_new_connector():
    t = _stored()
    with pytest.raises(InvalidDeliveryConnectorError):
        run(update_template(FakeDB(None), t, ReportTemplateUpdate(delivery_connector_id=uuid.uuid4())))


def test_update_filter_condition_need_not_be_a_report_column():
    t = _stored()  # its only column is call_status
    upd = ReportTemplateUpdate(filters={"date_range": {"preset": "last_day"}, "conditions": [
        {"field": "language", "op": "in", "values": ["hi"]}]})
    run(update_template(FakeDB(), t, upd))
    assert t.filters["conditions"][0]["field"] == "language"


def test_update_can_remove_a_column_used_by_a_stored_filter():
    t = _stored(filters={"date_range": {"preset": "last_day"}, "conditions": [
        {"field": "call_status", "op": "in", "values": ["busy"]}]})
    run(update_template(FakeDB(), t, ReportTemplateUpdate(fields=[{"source_field": "language"}])))
    assert t.fields[0]["source_field"] == "language"


def test_update_absolute_date_range_is_stored_as_iso_strings():
    t = _stored()
    run(update_template(FakeDB(), t, ReportTemplateUpdate(
        filters={"date_range": {"from": "2026-01-01", "to": "2026-01-31"}})))
    assert t.filters == {"conditions": [], "date_range": {"from": "2026-01-01", "to": "2026-01-31"}}


def test_update_scope_rules_on_merged_result():
    t = _stored()  # custom, with a date_range
    # Changing scope alone is checked against the stored filters.
    with pytest.raises(InvalidTemplateUpdateError, match="one-day"):
        run(update_template(FakeDB(), t, ReportTemplateUpdate(report_scope="daily")))
    with pytest.raises(InvalidTemplateUpdateError, match="campaign_id"):
        run(update_template(FakeDB(), _stored(), ReportTemplateUpdate(report_scope="campaign")))
    # Changing filters alone is checked against the stored scope.
    with pytest.raises(InvalidTemplateUpdateError, match="date_range"):
        run(update_template(FakeDB(), _stored(), ReportTemplateUpdate(filters=None)))
    # Scope and filters together are checked as a pair.
    t = _stored()  # no campaign_id column needed
    run(update_template(FakeDB(), t, ReportTemplateUpdate(
        report_scope="campaign",
        filters={"conditions": [{"field": "campaign_id", "op": "in", "values": ["c1"]}]})))
    assert t.report_scope.value == "campaign"


def test_unrelated_update_does_not_recheck_scope_rules():
    t = _stored(report_scope=ReportScope.CAMPAIGN, filters=None)  # an older, non-conforming row
    run(update_template(FakeDB(), t, ReportTemplateUpdate(name="Renamed")))
    assert t.name == "Renamed"
