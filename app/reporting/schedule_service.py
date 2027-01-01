"""Service-layer rules for report schedules."""
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.report_schedule import ReportSchedule
from app.models.report_template import ReportTemplate
from app.reporting.cron import next_run_at
from app.reporting.schedule_schemas import ReportScheduleCreate, ReportScheduleUpdate
from app.reporting.schemas import TemplateRuleError


class ScheduleRuleError(TemplateRuleError):
    pass


async def _active_template(db: AsyncSession, org_id: int, template_id: uuid.UUID) -> ReportTemplate:
    """A missing template and another org's template give the same error."""
    template = (
        await db.execute(
            select(ReportTemplate).where(
                ReportTemplate.id == template_id, ReportTemplate.org_id == org_id
            )
        )
    ).scalar_one_or_none()
    if template is None:
        raise ScheduleRuleError("report_template_id does not match a template.")
    if not template.is_active:
        raise ScheduleRuleError("report template is inactive.")
    return template


async def create_schedule(
    db: AsyncSession, org_id: int, created_by: uuid.UUID | None, data: ReportScheduleCreate
) -> ReportSchedule:
    template = await _active_template(db, org_id, data.report_template_id)
    schedule = ReportSchedule(
        org_id=org_id,
        created_by=created_by,
        report_template_id=template.id,
        cron_expression=data.cron_expression,
        is_active=True,
        next_run_at=next_run_at(data.cron_expression, template.timezone),
    )
    db.add(schedule)
    await db.flush()
    return schedule


async def update_schedule(
    db: AsyncSession, schedule: ReportSchedule, data: ReportScheduleUpdate
) -> ReportSchedule:
    changes = data.model_dump(exclude_unset=True)
    for name, value in changes.items():
        if value is None:
            raise ScheduleRuleError(f"{name} cannot be null")

    cron = changes.get("cron_expression", schedule.cron_expression)
    active = changes.get("is_active", schedule.is_active)
    # Recompute only when the timing changes, so re-sending the same values
    # never skips a run that is already due.
    if cron != schedule.cron_expression or active != schedule.is_active:
        if active:
            template = await _active_template(db, schedule.org_id, schedule.report_template_id)
            schedule.next_run_at = next_run_at(cron, template.timezone)
        else:
            schedule.next_run_at = None

    schedule.cron_expression = cron
    schedule.is_active = active
    await db.flush()
    return schedule


async def _active_schedules(db: AsyncSession, template: ReportTemplate) -> list[ReportSchedule]:
    query = select(ReportSchedule).where(
        ReportSchedule.report_template_id == template.id,
        ReportSchedule.org_id == template.org_id,
        ReportSchedule.is_active,
    )
    return list((await db.execute(query)).scalars().all())


async def reschedule_template(db: AsyncSession, template: ReportTemplate) -> None:
    """Recompute next_run_at for a template's active schedules after its timezone changes."""
    for schedule in await _active_schedules(db, template):
        schedule.next_run_at = next_run_at(schedule.cron_expression, template.timezone)


async def deactivate_template_schedules(
    db: AsyncSession, template: ReportTemplate
) -> list[ReportSchedule]:
    """Switch off a retired template's active schedules and return them.

    Reactivating the template does not switch them back on.
    """
    schedules = await _active_schedules(db, template)
    for schedule in schedules:
        schedule.is_active = False
        schedule.next_run_at = None
    return schedules
