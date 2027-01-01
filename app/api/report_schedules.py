import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit_actions
from app.api.report_templates import _audit, resolve_org_id, template_admin, template_viewer
from app.dependencies import get_db
from app.models.report_schedule import ReportSchedule
from app.models.users import Users
from app.reporting.schedule_schemas import (
    ReportScheduleCreate,
    ReportScheduleRead,
    ReportScheduleUpdate,
)
from app.reporting.schedule_service import ScheduleRuleError, create_schedule, update_schedule

router = APIRouter(prefix="/report-schedules", tags=["report-schedules"])


async def _get_schedule(db: AsyncSession, org_id: int, schedule_id: uuid.UUID) -> ReportSchedule:
    schedule = (
        await db.execute(
            select(ReportSchedule).where(
                ReportSchedule.id == schedule_id, ReportSchedule.org_id == org_id
            )
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Schedule not found.")
    return schedule


async def _or_422(db: AsyncSession, call):
    try:
        return await call
    except ScheduleRuleError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


def _log(request, user, org_id, action, schedule_id, meta=None):
    return _audit(request, user, org_id, action, schedule_id, meta, resource_type="report_schedule")


@router.post("", response_model=ReportScheduleRead, status_code=status.HTTP_201_CREATED)
async def create(
    body: ReportScheduleCreate,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    schedule = await _or_422(db, create_schedule(db, target_org, user.id, body))
    db.add(_log(request, user, target_org, audit_actions.SCHEDULE_CREATED, schedule.id))
    await db.commit()
    await db.refresh(schedule)
    return schedule


@router.get("", response_model=list[ReportScheduleRead])
async def list_schedules(
    org_id: int | None = Query(None),
    report_template_id: uuid.UUID | None = None,
    include_inactive: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    query = select(ReportSchedule).where(ReportSchedule.org_id == target_org)
    if report_template_id is not None:
        query = query.where(ReportSchedule.report_template_id == report_template_id)
    if not include_inactive:
        query = query.where(ReportSchedule.is_active)
    query = query.order_by(ReportSchedule.created_at.desc(), ReportSchedule.id).limit(limit).offset(offset)
    return (await db.execute(query)).scalars().all()


@router.get("/{schedule_id}", response_model=ReportScheduleRead)
async def get_one(
    schedule_id: uuid.UUID,
    org_id: int | None = Query(None),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    return await _get_schedule(db, resolve_org_id(user, org_id), schedule_id)


@router.patch("/{schedule_id}", response_model=ReportScheduleRead)
async def update(
    schedule_id: uuid.UUID,
    body: ReportScheduleUpdate,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    schedule = await _get_schedule(db, target_org, schedule_id)
    was_active = schedule.is_active
    await _or_422(db, update_schedule(db, schedule, body))
    action = (
        audit_actions.SCHEDULE_DEACTIVATED
        if was_active and not schedule.is_active
        else audit_actions.SCHEDULE_UPDATED
    )
    changed = sorted(body.model_dump(exclude_unset=True))
    db.add(_log(request, user, target_org, action, schedule.id, {"changed": changed}))
    await db.commit()
    await db.refresh(schedule)
    return schedule


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate(
    schedule_id: uuid.UUID,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    schedule = await _get_schedule(db, target_org, schedule_id)
    if schedule.is_active:
        schedule.is_active = False
        schedule.next_run_at = None
        db.add(_log(request, user, target_org, audit_actions.SCHEDULE_DEACTIVATED, schedule.id))
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
