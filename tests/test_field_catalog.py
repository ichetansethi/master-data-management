import dataclasses

import pytest

from app.reporting.field_catalog import (
    FIXED_FIELDS,
    FieldSource,
    FieldType,
    InvalidFieldNameError,
    UnknownFieldError,
    resolve_field,
    validate_format,
)


@pytest.mark.parametrize("ref", list(FIXED_FIELDS))
def test_fixed_fields_resolve(ref):
    f = resolve_field(ref)
    assert f.source is FieldSource.CALL_CORE and f.ref == ref


def test_fixed_types():
    assert resolve_field("duration_seconds").type is FieldType.INTEGER
    assert resolve_field("call_started_at").type is FieldType.DATETIME
    assert len(FIXED_FIELDS) == 7


@pytest.mark.parametrize(
    "ref,source,name",
    [
        ("audit.77097", FieldSource.AUDIT, "77097"),
        ("audit.greeting", FieldSource.AUDIT, "greeting"),
        ("lead.loan_type", FieldSource.LEAD, "loan_type"),
    ],
)
def test_prefixed_accept(ref, source, name):
    f = resolve_field(ref)
    assert (f.source, f.name, f.ref) == (source, name, ref)
    validate_format(ref)


@pytest.mark.parametrize(
    "ref",
    ["", "audit.", "lead.", "audit.a-b", "audit.a b", "audit.a.b", "lead.a.b",
     "other.x", "bad-name", "call status", None],
)
def test_reject_invalid(ref):
    with pytest.raises(InvalidFieldNameError):
        resolve_field(ref)
    with pytest.raises(InvalidFieldNameError):
        validate_format(ref)


def test_unknown_fixed_field():
    with pytest.raises(UnknownFieldError):
        resolve_field("nope")
    validate_format("nope")  # format is fine; only lookup fails


def test_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        resolve_field("call_id").name = "x"


def test_name_length_cap():
    assert resolve_field("audit." + "a" * 64).name == "a" * 64
    assert resolve_field("lead." + "a" * 64).name == "a" * 64
    for ref in ("audit." + "a" * 65, "lead." + "a" * 65, "a" * 65):
        with pytest.raises(InvalidFieldNameError):
            resolve_field(ref)
        with pytest.raises(InvalidFieldNameError):
            validate_format(ref)


def test_case_sensitive():
    with pytest.raises(UnknownFieldError):
        resolve_field("Call_ID")
