"""API tests for /report-schedules and on-demand runs, using a fake AsyncSession."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import audit_actions
from app.dependencies import get_current_user, get_db
from app.main import app
from app.models.report_run import ReportRun, ReportRunStatus
from app.models.report_schedule import ReportSchedule
from app.reporting.cron import check_cron, next_run_at
from tests.test_report_templates_api import ORG, OTHER_ORG, USER_ID, FakeSession, call, create


class Session(FakeSession):
    def __init__(self):
        super().__init__()
        self.schedules: list[ReportSchedule] = []
        self.runs: list[ReportRun] = []

    async def execute(self, stmt):
        if stmt.column_descriptions[0]["entity"] is ReportRun:
            return self._runs(stmt)
        if stmt.column_descriptions[0]["entity"] is not ReportSchedule:
            return await super().execute(stmt)
        params = list(stmt.compile().params.values())
        ids = [p for p in params if isinstance(p, uuid.UUID)]
        rows = [s for s in self.schedules if s.org_id in params
                and all(i in (s.id, s.report_template_id) for i in ids)]
        if "is_active" in str(stmt.whereclause):
            rows = [s for s in rows if s.is_active]
        return SimpleNamespace(
            scalar_one_or_none=lambda: rows[0] if rows else None,
            scalars=lambda: SimpleNamespace(all=lambda: rows),
        )

    def _runs(self, stmt):
        params = stmt.compile().params
        rows = [r for r in self.runs if all(
            getattr(r, name) == params[f"{name}_1"]
            for name in ("id", "org_id", "report_template_id", "status") if f"{name}_1" in params)]
        if "created_at DESC" in str(stmt):
            rows.sort(key=lambda r: r.created_at, reverse=True)
        return SimpleNamespace(
            scalar_one_or_none=lambda: rows[0] if rows else None,
            scalars=lambda: SimpleNamespace(all=lambda: rows),
        )

    async def flush(self):
        await super().flush()
        now = datetime.now(timezone.utc)
        for s in [o for o in self._pending if isinstance(o, ReportSchedule)]:
            s.id, s.created_at, s.updated_at = uuid.uuid4(), now, now
            self.schedules.append(s)
            self._pending.remove(s)

    async def commit(self):
        self.runs += [o for o in self._pending if isinstance(o, ReportRun)]
        self._pending = [o for o in self._pending if not isinstance(o, ReportRun)]
        await super().commit()


@pytest.fixture
def db():
    fake = Session()
    fake.user = SimpleNamespace(id=USER_ID, org_id=ORG, role_id=uuid.uuid4())

    async def _get_db():
        yield fake

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: fake.user
    yield fake
    app.dependency_overrides.clear()


def schedule(template_id, cron="0 9 * * *"):
    return call("POST", "/report-schedules",
                json={"report_template_id": template_id, "cron_expression": cron})


def test_next_run_uses_the_timezone_and_returns_utc():
    after = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert next_run_at("0 9 * * *", "Asia/Kolkata", after) == datetime(2027, 1, 2, 3, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", ["", "* * * *", "* * * * * *", "61 * * * *", "0 0 30 2 *", "a b c d e"])
def test_bad_cron_is_rejected(bad):
    with pytest.raises(ValueError):
        check_cron(bad)


def test_create_update_deactivate_and_audit(db):
    tid = create(timezone="Asia/Kolkata").json()["id"]
    r = schedule(tid)
    assert r.status_code == 201
    assert r.json()["next_run_at"].endswith("03:30:00Z")
    url = f"/report-schedules/{r.json()['id']}"
    assert call("PATCH", url, json={"cron_expression": "0 10 * * *"}).json()["next_run_at"].endswith("04:30:00Z")
    assert call("PATCH", url, json={"cron_expression": "nope"}).status_code == 422
    assert call("PATCH", url, json={"report_template_id": tid}).status_code == 422
    assert call("DELETE", url).status_code == 204
    assert call("DELETE", url).status_code == 204
    assert call("GET", url).json()["next_run_at"] is None
    assert call("GET", "/report-schedules").json() == []
    assert call("PATCH", url, json={"is_active": True}).json()["next_run_at"] is not None
    assert [a.action for a in db.audits][1:] == [
        audit_actions.SCHEDULE_CREATED, audit_actions.SCHEDULE_UPDATED,
        audit_actions.SCHEDULE_DEACTIVATED, audit_actions.SCHEDULE_UPDATED]


def test_template_must_be_active_and_in_the_same_org(db):
    tid = create().json()["id"]
    url = f"/report-schedules/{schedule(tid).json()['id']}"
    call("DELETE", url)
    call("DELETE", f"/report-templates/{tid}")
    assert schedule(tid).status_code == 422
    assert call("PATCH", url, json={"is_active": True}).status_code == 422
    db.user.org_id = OTHER_ORG
    assert schedule(tid).status_code == 422
    assert call("GET", url).status_code == 404
    assert call("DELETE", url).status_code == 404
    assert call("GET", "/report-schedules").json() == []


def test_template_timezone_change_moves_next_run(db):
    tid = create().json()["id"]
    url = f"/report-schedules/{schedule(tid).json()['id']}"
    call("PATCH", f"/report-templates/{tid}", json={"timezone": "Asia/Kolkata"})
    assert call("GET", url).json()["next_run_at"].endswith("03:30:00Z")


def test_schedule_roles(db):
    tid = create().json()["id"]
    for role in ("SUPERVISOR", "AUDITOR", "CAMPAIGN_MANAGER"):
        db.role_name = role
        assert schedule(tid).status_code == 403
        assert call("GET", "/report-schedules").status_code == 200
    db.role_name = "AGENT"
    assert call("GET", "/report-schedules").status_code == 403


@pytest.mark.parametrize("role,expected", [
    ("ADMIN", 201), ("ORG_ADMIN", 201), ("SUPERVISOR", 201), ("CAMPAIGN_MANAGER", 201),
    ("AUDITOR", 403), ("AGENT", 403)])
def test_trigger_roles(db, role, expected):
    tid = create().json()["id"]
    db.role_name = role
    assert call("POST", f"/report-templates/{tid}/runs").status_code == expected
    assert len(db.runs) == (expected == 201)


def test_trigger_snapshots_the_template_and_audits(db):
    tid = create().json()["id"]
    r = call("POST", f"/report-templates/{tid}/runs")
    assert r.json()["status"] == "pending" and r.json()["report_schedule_id"] is None
    call("PATCH", f"/report-templates/{tid}", json={"name": "Renamed"})
    run = db.runs[0]
    assert run.template_snapshot["name"] == "Daily" and run.triggered_by_user_id == USER_ID
    triggered = next(a for a in db.audits if a.action == audit_actions.REPORT_TRIGGERED)
    assert (triggered.resource_type, triggered.resource_id) == ("report_run", run.id)


def test_trigger_rejects_inactive_foreign_and_unqueryable_templates(db):
    bad = create(name="bad", filters={"date_range": {"preset": "last_day"}, "conditions": [
        {"field": "duration_seconds", "op": "in", "values": ["long"]}]}).json()["id"]
    assert call("POST", f"/report-templates/{bad}/runs").status_code == 422
    tid = create().json()["id"]
    db.user.org_id = OTHER_ORG
    assert call("POST", f"/report-templates/{tid}/runs").status_code == 404
    db.user.org_id = ORG
    call("DELETE", f"/report-templates/{tid}")
    assert call("POST", f"/report-templates/{tid}/runs").status_code == 409
    assert db.runs == []


@pytest.mark.parametrize("cron", ["0 8 * * *", "30 * * * *", "15 */2 * * *", "0 8,9 * * 1"])
def test_cron_at_most_hourly_is_accepted(cron):
    assert check_cron(cron) == cron


@pytest.mark.parametrize("cron", [
    "*/30 * * * *", "0,30 * * * *", "0-5 8 * * *", "* * * * *", "*/59 * * * *"])
def test_cron_more_often_than_hourly_is_rejected(db, cron):
    with pytest.raises(ValueError, match="once every 1 hour"):
        check_cron(cron)
    tid = create().json()["id"]
    assert schedule(tid, cron).status_code == 422
    url = f"/report-schedules/{schedule(tid).json()['id']}"
    assert call("PATCH", url, json={"cron_expression": cron}).status_code == 422


@pytest.mark.parametrize("retire", [
    lambda url: call("DELETE", url), lambda url: call("PATCH", url, json={"is_active": False})])
def test_retiring_a_template_deactivates_its_schedules(db, retire):
    tid = create().json()["id"]
    for _ in range(3):
        schedule(tid)
    call("DELETE", f"/report-schedules/{db.schedules[2].id}")
    before = len(db.audits)
    assert retire(f"/report-templates/{tid}").is_success
    assert [(s.is_active, s.next_run_at) for s in db.schedules] == [(False, None)] * 3
    added = db.audits[before:]
    assert [a.action for a in added] == [
        audit_actions.TEMPLATE_DEACTIVATED,
        audit_actions.SCHEDULE_DEACTIVATED, audit_actions.SCHEDULE_DEACTIVATED]
    assert {a.resource_id for a in added[1:]} == {s.id for s in db.schedules[:2]}
    assert all(a.event_metadata == {"reason": "template_deactivated"} for a in added[1:])

    assert call("PATCH", f"/report-templates/{tid}", json={"is_active": True}).status_code == 200
    assert not any(s.is_active for s in db.schedules)


def trigger(template_id):
    return call("POST", f"/report-templates/{template_id}/runs").json()["id"]


def test_run_list_is_newest_first_filtered_and_has_no_snapshot(db):
    tid, other = create().json()["id"], create(name="Other").json()["id"]
    old, new = trigger(tid), trigger(tid)
    trigger(other)
    db.runs[0].created_at -= timedelta(days=1)
    db.runs[0].status = ReportRunStatus.FAILED
    url = f"/report-templates/{tid}/runs"
    listed = call("GET", url).json()
    assert [r["id"] for r in listed] == [new, old]
    assert "template_snapshot" not in listed[0]
    assert [r["id"] for r in call("GET", url + "?status=failed").json()] == [old]
    assert call("GET", url + "?status=nope").status_code == 422
    assert call("GET", url + "?limit=201").status_code == 422
    assert call("GET", f"/report-runs/{old}").json()["template_snapshot"]["name"] == "Daily"


def test_org_run_list_spans_templates_and_stays_in_the_org(db):
    first = trigger(create().json()["id"])
    second = trigger(create(name="Other").json()["id"])
    db.runs[0].created_at -= timedelta(days=1)
    db.runs[0].status = ReportRunStatus.FAILED
    listed = call("GET", "/report-runs").json()
    assert [r["id"] for r in listed] == [second, first]
    assert "template_snapshot" not in listed[0]
    assert [r["id"] for r in call("GET", "/report-runs?status=failed").json()] == [first]
    db.user.org_id = OTHER_ORG
    assert call("GET", "/report-runs").json() == []


def test_runs_of_another_org_are_404(db):
    tid = create().json()["id"]
    run_id = trigger(tid)
    db.user.org_id = OTHER_ORG
    assert call("GET", f"/report-templates/{tid}/runs").status_code == 404
    assert call("GET", f"/report-runs/{run_id}").status_code == 404


@pytest.mark.parametrize("role,expected", [
    ("ADMIN", 200), ("ORG_ADMIN", 200), ("SUPERVISOR", 200), ("AUDITOR", 200),
    ("CAMPAIGN_MANAGER", 200), ("AGENT", 403), (None, 403)])
def test_run_read_roles(db, role, expected):
    tid = create().json()["id"]
    run_id = trigger(tid)
    db.role_name = role
    assert call("GET", f"/report-templates/{tid}/runs").status_code == expected
    assert call("GET", f"/report-runs/{run_id}").status_code == expected
    assert call("GET", "/report-runs").status_code == expected
