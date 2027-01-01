"""Pydantic schemas for the report schedule API."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from app.reporting.cron import check_cron


class ReportScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_template_id: uuid.UUID
    cron_expression: str

    @field_validator("cron_expression")
    @classmethod
    def _cron_is_valid(cls, v: str) -> str:
        return check_cron(v)


class ReportScheduleUpdate(BaseModel):
    """Partial update. A schedule can't be moved to another template."""

    model_config = ConfigDict(extra="forbid")

    cron_expression: str | None = None
    is_active: bool | None = None

    @field_validator("cron_expression")
    @classmethod
    def _cron_is_valid(cls, v):
        return None if v is None else check_cron(v)


class ReportScheduleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: int
    report_template_id: uuid.UUID
    cron_expression: str
    is_active: bool
    last_run_at: datetime | None
    next_run_at: datetime | None
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
