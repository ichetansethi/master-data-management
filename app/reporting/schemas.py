"""Pydantic schemas for the report template API."""
import uuid
from datetime import datetime
from functools import lru_cache
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models.report_template import (
    ReportDeliveryMethod,
    ReportExportFormat,
    ReportScope,
)
from app.models.report_run import ReportRunStatus
from app.reporting.field_catalog import resolve_field
from app.reporting.filters import (
    ReportFilters,
    check_scope_rules,
    filters_to_json,
)

@lru_cache(maxsize=1)
def _timezones() -> frozenset[str]:
    return frozenset(available_timezones())


MAX_RECIPIENTS = 10_000
MAX_FIELDS = 100


class TemplateRuleError(ValueError):
    """A business-rule violation the API reports as 422 (not an unexpected bug)."""


class DeliveryRuleError(TemplateRuleError):
    pass


def _dedupe_recipients(values: list[str]) -> list[str]:
    """Drop repeated addresses (case-insensitive), keeping the first spelling."""
    seen: set[str] = set()
    out = []
    for v in values:
        key = v.lower()
        if key not in seen:
            seen.add(key)
            out.append(v)
    return out


def _check_fields(values: list["TemplateField"]) -> list["TemplateField"]:
    refs = [f.source_field for f in values]
    dupes = sorted({r for r in refs if refs.count(r) > 1})
    if dupes:
        raise ValueError(f"duplicate source_field: {', '.join(dupes)}")
    return values


def _check_timezone(value: str) -> str:
    if value not in _timezones():
        raise ValueError(f"unknown IANA timezone: {value!r}")
    return value


class TemplateField(BaseModel):
    """One column of the report: where it comes from and how it is shown."""

    source_field: str
    # Optional for fixed fields (falls back to the catalog's default label);
    # required for audit./lead. fields, which have no default.
    display_label: str | None = Field(default=None, min_length=1, max_length=255)
    format: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _field_exists_and_labelled(self):
        definition = resolve_field(self.source_field)  # Invalid/UnknownFieldError are ValueErrors
        if self.display_label is None:
            if definition.default_label is None:
                raise ValueError(f"display_label is required for {self.source_field}")
            self.display_label = definition.default_label
        return self


class _TemplateOptions(BaseModel):
    export_format: ReportExportFormat = ReportExportFormat.CSV
    package_as_zip: bool = True
    delivery_method: ReportDeliveryMethod = ReportDeliveryMethod.EMAIL
    recipients: list[EmailStr] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    timezone: str = Field(default="UTC", max_length=50)
    # Required when delivery_method is s3 (also enforced by a DB CHECK).
    delivery_connector_id: uuid.UUID | None = None

    @field_validator("recipients")
    @classmethod
    def _recipients_unique(cls, v: list[str]) -> list[str]:
        return _dedupe_recipients(v)

    @field_validator("timezone")
    @classmethod
    def _timezone_is_iana(cls, v: str) -> str:
        return _check_timezone(v)


def check_delivery(
    delivery_method: ReportDeliveryMethod,
    recipients: list[str],
    delivery_connector_id: uuid.UUID | None,
) -> None:
    """Cross-field delivery rules. Reuse on the merged result of a PATCH."""
    if delivery_method is ReportDeliveryMethod.EMAIL and not recipients:
        raise DeliveryRuleError("at least one recipient is required when delivery_method is email")
    if delivery_method is ReportDeliveryMethod.S3 and delivery_connector_id is None:
        raise DeliveryRuleError("delivery_connector_id is required when delivery_method is s3")


class ReportTemplateCreate(_TemplateOptions):
    name: str = Field(min_length=1, max_length=255)
    report_scope: ReportScope
    fields: list[TemplateField] = Field(min_length=1, max_length=MAX_FIELDS)
    filters: ReportFilters | None = None

    @field_validator("fields")
    @classmethod
    def _fields_unique(cls, v):
        return _check_fields(v)

    @model_validator(mode="after")
    def _delivery_rules(self):
        check_delivery(self.delivery_method, self.recipients, self.delivery_connector_id)
        check_scope_rules(self.report_scope, filters_to_json(self.filters))
        return self


class ReportTemplateUpdate(BaseModel):
    """Partial update: only the fields sent are changed.

    Cross-field rules (delivery, and report_scope vs. filters) depend on the
    stored row, so the service checks them on the merged result.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    report_scope: ReportScope | None = None
    fields: list[TemplateField] | None = Field(default=None, min_length=1, max_length=MAX_FIELDS)
    filters: ReportFilters | None = None
    is_active: bool | None = None
    export_format: ReportExportFormat | None = None
    package_as_zip: bool | None = None
    delivery_method: ReportDeliveryMethod | None = None
    recipients: list[EmailStr] | None = Field(default=None, max_length=MAX_RECIPIENTS)
    timezone: str | None = Field(default=None, max_length=50)
    delivery_connector_id: uuid.UUID | None = None

    @field_validator("fields")
    @classmethod
    def _fields_unique(cls, v):
        return None if v is None else _check_fields(v)

    @field_validator("recipients")
    @classmethod
    def _recipients_unique(cls, v):
        return None if v is None else _dedupe_recipients(v)

    @field_validator("timezone")
    @classmethod
    def _timezone_is_iana(cls, v):
        return None if v is None else _check_timezone(v)


class TemplateFieldRead(BaseModel):
    """Output shape for a field. No validators: old templates must always load,
    even if a catalog field they use is later removed."""

    source_field: str
    display_label: str
    format: str | None = None


class ReportTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: int
    name: str
    report_scope: ReportScope
    fields: list[TemplateFieldRead]
    filters: dict | None
    is_active: bool
    export_format: ReportExportFormat
    package_as_zip: bool
    delivery_method: ReportDeliveryMethod
    recipients: list[str]
    timezone: str
    delivery_connector_id: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ReportRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: int
    report_template_id: uuid.UUID
    report_schedule_id: uuid.UUID | None
    status: ReportRunStatus
    triggered_by_user_id: uuid.UUID | None
    created_at: datetime
    scheduled_for: datetime | None
    retry_count: int
    error_message: str | None
    file_s3_key: str | None
    generated_at: datetime | None
    delivered_at: datetime | None


class ReportRunDetail(ReportRunRead):
    """One run with the template copy it was generated from. Lists leave it out."""

    template_snapshot: dict
