import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.report_templates import resolve_org_id, template_viewer
from app.dependencies import get_db
from app.models.report_run import ReportRun, ReportRunStatus
from app.models.users import Users
from app.reporting.schemas import ReportRunDetail, ReportRunRead

router = APIRouter(prefix="/report-runs", tags=["report-runs"])


@router.get("", response_model=list[ReportRunRead])
async def list_org_runs(
    org_id: int | None = Query(None),
    run_status: ReportRunStatus | None = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    """Runs across all of an org's templates, newest first, e.g. ``?status=failed``."""
    query = select(ReportRun).where(ReportRun.org_id == resolve_org_id(user, org_id))
    if run_status is not None:
        query = query.where(ReportRun.status == run_status)
    query = query.order_by(ReportRun.created_at.desc(), ReportRun.id).limit(limit).offset(offset)
    return (await db.execute(query)).scalars().all()


@router.get("/{run_id}", response_model=ReportRunDetail)
async def get_one(
    run_id: uuid.UUID,
    org_id: int | None = Query(None),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    run = (
        await db.execute(
            select(ReportRun).where(ReportRun.id == run_id, ReportRun.org_id == target_org)
        )
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found.")
    return run
