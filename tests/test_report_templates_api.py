"""API tests for /report-templates using a fake AsyncSession (no database).

The real require_role dependency runs; only get_current_user and get_db are
replaced, so role checks, org scoping, 404/409/422 mapping and audit rows are
all exercised.
"""
import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from app import audit_actions
from app.dependencies import get_current_user, get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.connector import Connector, ConnectorType
from app.models.report_schedule import ReportSchedule
from app.models.report_template import ReportTemplate
from app.models.roles import Roles

ORG, OTHER_ORG = 1234567890, 1234567891
USER_ID = uuid.uuid4()
NAME_INDEX = "uix_report_templates_org_id_name_active"


class FakeSession:
    def __init__(self):
        self.role_name: str | None = "ORG_ADMIN"
        self.templates: list[ReportTemplate] = []
        self.connectors: list[SimpleNamespace] = []
        self.audits: list[AuditLog] = []
        self._pending: list = []
        self.commits = 0

    async def execute(self, stmt):
        entity = stmt.column_descriptions[0]["entity"]
        params = list(stmt.compile().params.values())
        if entity is Roles:
            rows = [SimpleNamespace(name=self.role_name)] if self.role_name else []
        elif entity is Connector:
            rows = [c for c in self.connectors if c.id in params and c.org_id in params]
        elif entity is ReportTemplate:
            rows = [t for t in self.templates if t.org_id in params and
                    (not any(isinstance(p, uuid.UUID) for p in params) or t.id in params)]
            if "is_active" in str(stmt.whereclause):
                rows = [t for t in rows if t.is_active]
        elif entity is ReportSchedule:
            rows = []
        else:
            raise AssertionError(f"unexpected query on {entity}")
        return SimpleNamespace(
            scalar_one_or_none=lambda: rows[0] if rows else None,
            scalars=lambda: SimpleNamespace(all=lambda: rows),
        )

    def add(self, obj):
        self._pending.append(obj)

    async def flush(self):
        now = datetime.now(timezone.utc)
        new = [o for o in self._pending if isinstance(o, ReportTemplate)]
        for t in new:
            t.id = t.id or uuid.uuid4()
            t.is_active = True if t.is_active is None else t.is_active
            t.created_at = t.created_at or now
            t.updated_at = now
        candidates = self.templates + [t for t in new if t not in self.templates]
        seen = set()
        for t in candidates:
            if t.is_active:
                key = (t.org_id, t.name)
                if key in seen:
                    self._pending = [o for o in self._pending if o not in new]
                    raise IntegrityError("INSERT", {}, Exception(f'duplicate key "{NAME_INDEX}"'))
                seen.add(key)
        self.templates += [t for t in new if t not in self.templates]
        self._pending = [o for o in self._pending if o not in new]

    async def commit(self):
        for o in self._pending:
            if isinstance(o, AuditLog):
                o.id = uuid.uuid4()
                self.audits.append(o)
        self._pending = []
        self.commits += 1

    async def rollback(self):
        self._pending = []

    async def refresh(self, _obj):
        pass


@pytest.fixture
def db():
    fake = FakeSession()
    user = SimpleNamespace(id=USER_ID, org_id=ORG, role_id=uuid.uuid4())

    async def _get_db():
        yield fake

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: user
    fake.user = user
    yield fake
    app.dependency_overrides.clear()


def call(method, url, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, url, **kw)
    return asyncio.run(go())


def body(**over):
    d = {"name": "Daily", "report_scope": "custom",
         "filters": {"date_range": {"preset": "last_7_days"}},
         "fields": [{"source_field": "call_status"}], "recipients": ["a@example.com"]}
    d.update(over)
    return d


def create(**over):
    return call("POST", "/report-templates", json=body(**over))


# ---- roles -----------------------------------------------------------------

@pytest.mark.parametrize("role", ["ADMIN", "ORG_ADMIN", "SUPERVISOR", "AUDITOR", "CAMPAIGN_MANAGER"])
def test_view_roles_can_list_and_get(db, role):
    db.role_name = "ORG_ADMIN"
    tid = create().json()["id"]
    db.role_name = role
    assert call("GET", "/report-templates").status_code == 200
    assert call("GET", f"/report-templates/{tid}").status_code == 200


@pytest.mark.parametrize("role", ["SUPERVISOR", "AUDITOR", "CAMPAIGN_MANAGER", "AGENT", None])
def test_only_admins_can_configure(db, role):
    db.role_name = "ORG_ADMIN"
    tid = create().json()["id"]
    db.role_name = role
    assert create(name="Other").status_code == 403
    assert call("PATCH", f"/report-templates/{tid}", json={"name": "X"}).status_code == 403
    assert call("DELETE", f"/report-templates/{tid}").status_code == 403
    assert len(db.templates) == 1


def test_unknown_role_cannot_view(db):
    db.role_name = "AGENT"
    assert call("GET", "/report-templates").status_code == 403
    db.role_name = None
    assert call("GET", "/report-templates").status_code == 403


# ---- create / read ---------------------------------------------------------

def test_create_returns_201_with_defaults_and_default_label(db):
    r = create()
    assert r.status_code == 201
    t = r.json()
    assert (t["export_format"], t["package_as_zip"], t["delivery_method"], t["timezone"]) == ("csv", True, "email", "UTC")
    assert t["fields"] == [{"source_field": "call_status", "display_label": "Call Status", "format": None}]
    assert t["org_id"] == ORG and t["created_by"] == str(USER_ID)


def test_get_unknown_and_other_org_are_404(db):
    assert call("GET", f"/report-templates/{uuid.uuid4()}").status_code == 404
    tid = create().json()["id"]
    db.user.org_id = OTHER_ORG
    assert call("GET", f"/report-templates/{tid}").status_code == 404
    assert call("PATCH", f"/report-templates/{tid}", json={"name": "X"}).status_code == 404
    assert call("DELETE", f"/report-templates/{tid}").status_code == 404
    assert call("GET", "/report-templates").json() == []


def test_internal_user_needs_valid_org_id(db):
    db.user.org_id = None
    assert call("GET", "/report-templates").status_code == 400
    assert call("GET", "/report-templates?org_id=5").status_code == 400
    assert call("GET", f"/report-templates?org_id={ORG}").status_code == 200


def test_list_hides_inactive_unless_asked(db):
    tid = create().json()["id"]
    create(name="B")
    call("DELETE", f"/report-templates/{tid}")
    assert len(call("GET", "/report-templates").json()) == 1
    assert len(call("GET", "/report-templates?include_inactive=true").json()) == 2


# ---- conflicts and validation ------------------------------------------------

def test_duplicate_active_name_is_409_and_writes_no_audit(db):
    assert create().status_code == 201
    audits = len(db.audits)
    assert create().status_code == 409
    assert len(db.audits) == audits and len(db.templates) == 1


def test_rename_into_clash_is_409_and_retired_name_is_reusable(db):
    a = create(name="A").json()["id"]
    create(name="B")
    assert call("PATCH", f"/report-templates/{a}", json={"name": "B"}).status_code == 409
    call("DELETE", f"/report-templates/{a}")
    assert create(name="A").status_code == 201


def test_xlsx_export_is_rejected(db):
    assert create(export_format="xlsx").status_code == 422
    assert db.templates == []
    tid = create().json()["id"]
    assert call("PATCH", f"/report-templates/{tid}", json={"export_format": "xlsx"}).status_code == 422


def test_delivery_rule_violations_are_422(db):
    assert create(recipients=[]).status_code == 422
    assert create(delivery_method="s3", recipients=[]).status_code == 422
    assert db.templates == []


def test_connector_must_be_own_org_active_s3(db):
    mk = lambda org, type=ConnectorType.S3, active=True: SimpleNamespace(
        id=uuid.uuid4(), org_id=org, type=type, is_active=active)
    good, foreign, csv_, dead = mk(ORG), mk(OTHER_ORG), mk(ORG, ConnectorType.CSV), mk(ORG, active=False)
    db.connectors += [good, foreign, csv_, dead]
    s3 = dict(delivery_method="s3", recipients=[])
    for bad in (foreign, csv_, dead):
        assert create(name=str(bad.id), delivery_connector_id=str(bad.id), **s3).status_code == 422
    assert create(delivery_connector_id=str(good.id), **s3).status_code == 201


def test_invalid_filters_and_fields_are_422(db):
    assert create(filters={"bogus": 1}).status_code == 422
    assert create(filters={"date_range": {"preset": "last_day"}, "conditions": [{"field": "nope", "op": "in", "values": ["x"]}]}).status_code == 422
    assert create(fields=[{"source_field": "call_id"}, {"source_field": "call_id"}]).status_code == 422
    assert create(fields=[{"source_field": "audit.77097"}]).status_code == 422  # no default label
    assert db.templates == []


def test_filter_field_need_not_be_a_report_column(db):
    cond = {"field": "language", "op": "in", "values": ["hi"]}
    r = create(filters={"date_range": {"preset": "last_day"}, "conditions": [cond]})  # column is call_status only
    assert r.status_code == 201
    tid = r.json()["id"]
    # Dropping or replacing columns is fine even when a stored filter uses another field.
    r = call("PATCH", f"/report-templates/{tid}", json={"fields": [{"source_field": "call_id"}]})
    assert r.status_code == 200 and db.templates[0].filters["conditions"] == [cond]


def test_campaign_template_saves_without_a_campaign_id_column(db):
    r = create(report_scope="campaign", filters={"conditions": [
        {"field": "campaign_id", "op": "in", "values": ["c1"]}]})
    assert r.status_code == 201


def test_patch_null_connector_clear_rule(db):
    tid = create().json()["id"]
    assert call("PATCH", f"/report-templates/{tid}", json={"delivery_method": "s3"}).status_code == 422
    assert call("PATCH", f"/report-templates/{tid}", json={"name": None}).status_code == 422


# ---- audit rows ----------------------------------------------------------------

def test_audit_rows(db):
    tid = create().json()["id"]
    call("PATCH", f"/report-templates/{tid}", json={"name": "Renamed", "timezone": "Asia/Kolkata"})
    call("DELETE", f"/report-templates/{tid}")
    call("DELETE", f"/report-templates/{tid}")  # already retired: nothing more to log
    assert [a.action for a in db.audits] == [
        audit_actions.TEMPLATE_CREATED, audit_actions.TEMPLATE_UPDATED, audit_actions.TEMPLATE_DEACTIVATED]
    created, updated, _ = db.audits
    assert (created.user_id, created.org_id, created.resource_type) == (USER_ID, ORG, "report_template")
    assert str(created.resource_id) == tid
    assert updated.event_metadata == {"changed": ["name", "timezone"]}


def test_patch_is_active_false_logs_deactivated(db):
    tid = create().json()["id"]
    call("PATCH", f"/report-templates/{tid}", json={"is_active": False})
    assert db.audits[-1].action == audit_actions.TEMPLATE_DEACTIVATED


def test_scope_rules_are_422_on_create_and_patch(db):
    assert create(report_scope="campaign", filters=None).status_code == 422
    assert create(report_scope="daily", filters={"date_range": {"preset": "last_7_days"}}).status_code == 422
    assert create(filters=None).status_code == 422  # custom needs a date_range
    assert create(filters={"date_range": {"preset": "last_day"}, "conditions": [
        {"field": "call_status", "op": "in", "values": ["COMPLETED"]}]}).status_code == 422
    assert db.templates == []
    tid = create().json()["id"]
    assert call("PATCH", f"/report-templates/{tid}", json={"report_scope": "campaign"}).status_code == 422
    assert call("PATCH", f"/report-templates/{tid}", json={"filters": None}).status_code == 422
    assert call("PATCH", f"/report-templates/{tid}", json={"name": "Renamed"}).status_code == 200


def test_filters_round_trip_with_from_to_keys(db):
    r = create(report_scope="daily", filters={"date_range": {"from": "2026-03-05", "to": "2026-03-05"}})
    assert r.status_code == 201
    assert r.json()["filters"] == {"conditions": [], "date_range": {"from": "2026-03-05", "to": "2026-03-05"}}
