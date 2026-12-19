"""Validation for ReportTemplate.filters.

Shape::

    {"date_range": {"preset": "last_7_days"}            # or {"from": "2026-01-01", "to": "2026-01-31"}
     "conditions": [{"field": "call_status", "op": "in", "values": ["answered", "busy"]}]}

Unknown keys are rejected everywhere. A condition may use any valid catalog
field; it does not have to be one of the template's report columns.
``last_day`` is the previous calendar day. ``check_scope_rules`` enforces what
each report_scope needs from the filters.
"""
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.reporting.field_catalog import resolve_field

MAX_CONDITIONS = 20
MAX_CONDITION_VALUES = 100
MAX_RANGE_DAYS = 366  # inclusive, for an absolute range

DatePreset = Literal["last_day", "last_7_days", "last_30_days"]
CALL_STATUS_VALUES = frozenset({"answered", "busy", "no_answer", "failed"})


class DateRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset: DatePreset | None = None
    # "from" is a Python keyword, so the attribute is from_ and the JSON key "from".
    from_: date | None = Field(default=None, alias="from")
    to: date | None = None

    @model_validator(mode="after")
    def _preset_or_absolute(self):
        absolute = self.from_ is not None or self.to is not None
        if self.preset is not None and absolute:
            raise ValueError("use either preset or from/to, not both")
        if self.preset is None:
            if self.from_ is None or self.to is None:
                raise ValueError("date_range needs a preset, or both from and to")
            if self.to < self.from_:
                raise ValueError("to must not be before from")
            if (self.to - self.from_).days + 1 > MAX_RANGE_DAYS:
                raise ValueError(f"absolute date range is limited to {MAX_RANGE_DAYS} days")
        return self


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    op: Literal["in"]
    values: list[str | int | float | bool] = Field(min_length=1, max_length=MAX_CONDITION_VALUES)

    @field_validator("field")
    @classmethod
    def _field_in_catalog(cls, v: str) -> str:
        resolve_field(v)
        return v

    @model_validator(mode="after")
    def _call_status_values(self):
        if self.field == "call_status":
            bad = [v for v in self.values if v not in CALL_STATUS_VALUES]
            if bad:
                raise ValueError(
                    f"call_status values must be one of {sorted(CALL_STATUS_VALUES)}; got {bad}"
                )
        return self


class ReportFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date_range: DateRange | None = None
    conditions: list[Condition] = Field(default_factory=list, max_length=MAX_CONDITIONS)


def filters_to_json(filters: ReportFilters | None) -> dict | None:
    return None if filters is None else filters.model_dump(mode="json", exclude_none=True, by_alias=True)


def check_scope_rules(report_scope, filters: dict | None) -> None:
    """What each report_scope needs from the (JSON form of the) filters.

    daily    a date_range covering exactly one day (last_day, or from == to)
    campaign a condition on campaign_id
    custom   a date_range
    """
    scope = getattr(report_scope, "value", report_scope)
    filters = filters or {}
    date_range = filters.get("date_range")
    if scope == "daily":
        one_day = date_range is not None and (
            date_range.get("preset") == "last_day"
            or (date_range.get("from") is not None and date_range.get("from") == date_range.get("to"))
        )
        if not one_day:
            raise ValueError("a daily report needs a one-day date_range (last_day, or from equal to to)")
    elif scope == "campaign":
        if not any(c["field"] == "campaign_id" for c in filters.get("conditions", [])):
            raise ValueError("a campaign report needs a condition on campaign_id")
    elif scope == "custom":
        if date_range is None:
            raise ValueError("a custom report needs a date_range")
