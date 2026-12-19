import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit_actions
from app.dependencies import get_db, require_role
from app.models.audit_log import AuditLog
from app.models.report_template import ReportTemplate
from app.models.users import Users
from app.org_id import is_ten_digit_org_id
from app.reporting.schemas import (
    ReportTemplateCreate,
    ReportTemplateRead,
    ReportTemplateUpdate,
    TemplateRuleError,
)
from app.reporting.template_service import create_template, update_template

router = APIRouter(prefix="/report-templates", tags=["report-templates"])

# Module-level so tests can override them with app.dependency_overrides.
# Configuring templates is limited to admins; viewing is open to more roles.
template_admin = require_role(["ADMIN", "ORG_ADMIN"])
template_viewer = require_role(["ADMIN", "ORG_ADMIN", "SUPERVISOR", "AUDITOR", "CAMPAIGN_MANAGER"])

NAME_INDEX = "uix_report_templates_org_id_name_active"


def resolve_org_id(user: Users, org_id: int | None) -> int:
    """Org users act on their own org; internal users must name one."""
    if user.org_id is not None:
        return user.org_id
    if org_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Internal users must specify an org_id.",
        )
    if not is_ten_digit_org_id(org_id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "org_id must be a 10-digit number.")
    return org_id


async def _get_template(db: AsyncSession, org_id: int, template_id: uuid.UUID) -> ReportTemplate:
    template = (
        await db.execute(
            select(ReportTemplate).where(
                ReportTemplate.id == template_id, ReportTemplate.org_id == org_id
            )
        )
    ).scalar_one_or_none()
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Template not found.")
    return template


def _audit(request: Request, user: Users, org_id: int, action: str, template_id, meta=None):
    return AuditLog(
        user_id=user.id,
        org_id=org_id,
        action=action,
        resource_type="report_template",
        resource_id=template_id,
        event_metadata=meta,
        ip_address=request.client.host if request.client else None,
    )


async def _commit(db: AsyncSession) -> None:
    """Commit; a clash with another active template's name becomes a 409."""
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if NAME_INDEX in str(exc.orig):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "An active template with this name already exists.",
            ) from None
        raise


async def _flush_or_conflict(db: AsyncSession, call):
    try:
        return await call
    except IntegrityError as exc:
        await db.rollback()
        if NAME_INDEX in str(exc.orig):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "An active template with this name already exists.",
            ) from None
        raise
    except TemplateRuleError as exc:  # delivery rules, connector checks, null columns
        await db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.post("", response_model=ReportTemplateRead, status_code=status.HTTP_201_CREATED)
async def create(
    body: ReportTemplateCreate,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    template = await _flush_or_conflict(db, create_template(db, target_org, user.id, body))
    db.add(_audit(request, user, target_org, audit_actions.TEMPLATE_CREATED, template.id))
    await _commit(db)
    await db.refresh(template)
    return template


@router.get("", response_model=list[ReportTemplateRead])
async def list_templates(
    org_id: int | None = Query(None),
    include_inactive: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    query = select(ReportTemplate).where(ReportTemplate.org_id == target_org)
    if not include_inactive:
        query = query.where(ReportTemplate.is_active)
    query = query.order_by(ReportTemplate.created_at.desc(), ReportTemplate.id).limit(limit).offset(offset)
    return (await db.execute(query)).scalars().all()


@router.get("/{template_id}", response_model=ReportTemplateRead)
async def get_one(
    template_id: uuid.UUID,
    org_id: int | None = Query(None),
    user: Users = Depends(template_viewer),
    db: AsyncSession = Depends(get_db),
):
    return await _get_template(db, resolve_org_id(user, org_id), template_id)


@router.patch("/{template_id}", response_model=ReportTemplateRead)
async def update(
    template_id: uuid.UUID,
    body: ReportTemplateUpdate,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    target_org = resolve_org_id(user, org_id)
    template = await _get_template(db, target_org, template_id)
    changed = sorted(body.model_dump(exclude_unset=True))
    was_active = template.is_active
    await _flush_or_conflict(db, update_template(db, template, body))
    action = (
        audit_actions.TEMPLATE_DEACTIVATED
        if was_active and not template.is_active
        else audit_actions.TEMPLATE_UPDATED
    )
    db.add(_audit(request, user, target_org, action, template.id, {"changed": changed}))
    await _commit(db)
    await db.refresh(template)  # updated_at is set server-side on UPDATE
    return template


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate(
    template_id: uuid.UUID,
    request: Request,
    org_id: int | None = Query(None),
    user: Users = Depends(template_admin),
    db: AsyncSession = Depends(get_db),
):
    """Retire a template (soft delete); its runs keep their snapshot."""
    target_org = resolve_org_id(user, org_id)
    template = await _get_template(db, target_org, template_id)
    if template.is_active:
        template.is_active = False
        db.add(_audit(request, user, target_org, audit_actions.TEMPLATE_DEACTIVATED, template.id))
        await _commit(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
