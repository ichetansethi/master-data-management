"""Service-layer rules for report templates that need the DB or the stored row."""
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connector import Connector, ConnectorType
from app.models.report_template import ReportDeliveryMethod, ReportTemplate
from app.reporting.filters import (
    check_scope_rules,
    filters_to_json,
)
from app.reporting.schemas import (
    ReportTemplateCreate,
    ReportTemplateUpdate,
    TemplateRuleError,
    check_delivery,
)


class InvalidDeliveryConnectorError(TemplateRuleError):
    """The connector can't be used for delivery by this org."""


class InvalidTemplateUpdateError(TemplateRuleError):
    """The update would leave a required column empty."""


async def validate_delivery_connector(
    db: AsyncSession, org_id: int, connector_id: uuid.UUID | None
) -> None:
    """Connector must exist, belong to org_id, be active and be an S3 connector.

    A missing connector and another org's connector give the same error, so the
    API doesn't reveal which connector IDs exist in other orgs.
    """
    if connector_id is None:
        return
    connector = (
        await db.execute(
            select(Connector).where(
                Connector.id == connector_id, Connector.org_id == org_id
            )
        )
    ).scalar_one_or_none()
    if connector is None:
        raise InvalidDeliveryConnectorError("delivery_connector_id does not match a connector.")
    if connector.type is not ConnectorType.S3:
        raise InvalidDeliveryConnectorError("delivery connector must be an S3 connector.")
    if not connector.is_active:
        raise InvalidDeliveryConnectorError("delivery connector is inactive.")


async def create_template(
    db: AsyncSession, org_id: int, created_by: uuid.UUID | None, data: ReportTemplateCreate
) -> ReportTemplate:
    await validate_delivery_connector(db, org_id, data.delivery_connector_id)
    template = ReportTemplate(
        org_id=org_id,
        created_by=created_by,
        **data.model_dump(mode="python", exclude={"fields", "filters"}),
        fields=[f.model_dump() for f in data.fields],
        filters=filters_to_json(data.filters),
    )
    db.add(template)
    await db.flush()
    return template


async def update_template(
    db: AsyncSession, template: ReportTemplate, data: ReportTemplateUpdate
) -> ReportTemplate:
    """Apply a partial update.

    Only fields the client sent are applied (exclude_unset), so an explicit
    ``"delivery_connector_id": null`` clears the connector while omitting the
    key leaves it alone. Delivery rules are re-checked on the merged result.
    """
    changes = data.model_dump(mode="python", exclude_unset=True)
    for non_nullable in ("name", "report_scope", "fields", "export_format",
                         "package_as_zip", "delivery_method", "recipients",
                         "timezone", "is_active"):
        if non_nullable in changes and changes[non_nullable] is None:
            raise InvalidTemplateUpdateError(f"{non_nullable} cannot be null")

    if "filters" in changes:
        changes["filters"] = filters_to_json(data.filters)  # dates -> ISO strings for JSONB
    # Scope rules only when scope or filters change, so an unrelated edit
    # (e.g. a rename) never trips over an older row.
    if "report_scope" in changes or "filters" in changes:
        final_filters = changes["filters"] if "filters" in changes else template.filters
        try:
            check_scope_rules(changes.get("report_scope", template.report_scope), final_filters)
        except ValueError as exc:
            raise InvalidTemplateUpdateError(str(exc)) from None

    merged = {
        "delivery_method": template.delivery_method,
        "recipients": template.recipients,
        "delivery_connector_id": template.delivery_connector_id,
    }
    merged.update({k: v for k, v in changes.items() if k in merged})
    check_delivery(**merged)
    # Re-check the connector when it, or the delivery method, changes: switching
    # to s3 must not keep a stale or wrong-type connector.
    if "delivery_connector_id" in changes or "delivery_method" in changes:
        if merged["delivery_method"] is ReportDeliveryMethod.S3 or "delivery_connector_id" in changes:
            await validate_delivery_connector(db, template.org_id, merged["delivery_connector_id"])

    for key, value in changes.items():
        setattr(template, key, value)
    await db.flush()
    return template
