"""Catalog of fields that reports can reference.

References look like ``call_status`` (fixed call_core field), ``audit.<id>``
or ``lead.<name>``. Names after a prefix may contain letters, digits and
underscores only.
"""
import re
from dataclasses import dataclass
from enum import Enum


class FieldSource(str, Enum):
    CALL_CORE = "call_core"
    AUDIT = "audit"
    LEAD = "lead"


class FieldType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DATETIME = "datetime"


class FieldCatalogError(ValueError):
    pass


class UnknownFieldError(FieldCatalogError):
    pass


class InvalidFieldNameError(FieldCatalogError):
    pass


@dataclass(frozen=True)
class FieldDefinition:
    ref: str
    name: str
    source: FieldSource
    type: FieldType
    # Label shown in report headers unless the template overrides it. Dynamic
    # (audit./lead.) fields have none, so templates must name them.
    default_label: str | None = None


def _fixed(name: str, type_: FieldType, label: str) -> FieldDefinition:
    return FieldDefinition(name, name, FieldSource.CALL_CORE, type_, label)


FIXED_FIELDS: dict[str, FieldDefinition] = {
    f.ref: f
    for f in (
        _fixed("call_id", FieldType.STRING, "Call ID"),
        _fixed("customer_id", FieldType.STRING, "Customer ID"),
        _fixed("campaign_id", FieldType.STRING, "Campaign ID"),
        _fixed("call_status", FieldType.STRING, "Call Status"),
        _fixed("duration_seconds", FieldType.INTEGER, "Duration (seconds)"),
        _fixed("language", FieldType.STRING, "Language"),
        _fixed("call_started_at", FieldType.DATETIME, "Call Start Time"),
    )
}

PREFIXES = {"audit": FieldSource.AUDIT, "lead": FieldSource.LEAD}
NAME_PATTERN = re.compile(r"[A-Za-z0-9_]{1,64}")


def validate_format(ref: str) -> None:
    """Check shape only (no catalog lookup). Raises InvalidFieldNameError."""
    if not isinstance(ref, str) or not ref:
        raise InvalidFieldNameError("field reference must be a non-empty string")
    prefix, sep, name = ref.partition(".")
    if not sep:
        if not NAME_PATTERN.fullmatch(ref):
            raise InvalidFieldNameError(f"invalid field name: {ref!r}")
        return
    if prefix not in PREFIXES:
        raise InvalidFieldNameError(f"unknown prefix in {ref!r}")
    if not NAME_PATTERN.fullmatch(name):
        raise InvalidFieldNameError(
            f"invalid name after '{prefix}.': {name!r} "
            "(letters, digits and underscores only)"
        )


def resolve_field(ref: str) -> FieldDefinition:
    validate_format(ref)
    prefix, sep, name = ref.partition(".")
    if sep:
        # Dynamic fields are not in a static catalog; values are read as strings.
        return FieldDefinition(ref, name, PREFIXES[prefix], FieldType.STRING)
    try:
        return FIXED_FIELDS[ref]
    except KeyError:
        raise UnknownFieldError(f"unknown field: {ref!r}") from None
