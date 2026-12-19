import uuid
import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Enum, ForeignKey, Index, String, func, text, true
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB, TIMESTAMP

from app.database_app import BaseApp
from app.org_id import ORG_ID_MAX, ORG_ID_MIN


class ReportScope(str, enum.Enum):
    DAILY = "daily"
    CAMPAIGN = "campaign"
    CUSTOM = "custom"


class ReportExportFormat(str, enum.Enum):
    CSV = "csv"
    XLSX = "xlsx"


class ReportDeliveryMethod(str, enum.Enum):
    EMAIL = "email"
    S3 = "s3"


class ReportTemplate(BaseApp):

    __tablename__ = "report_templates"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("clients.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    report_scope: Mapped[ReportScope] = mapped_column(Enum(ReportScope, name="reportscope", values_callable=lambda e: [m.value for m in e]), nullable=False)
    # Ordered list of {source_field, display_label, format}.
    fields: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    # e.g. {"date_range": ..., "campaign_id": ...}
    filters: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Retire a template without deleting it; its runs keep their snapshot.
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    export_format: Mapped[ReportExportFormat] = mapped_column(
        Enum(ReportExportFormat, name="reportexportformat", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=ReportExportFormat.CSV,
        server_default="csv",
    )
    package_as_zip: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    # SFTP is added later with ALTER TYPE ... ADD VALUE.
    delivery_method: Mapped[ReportDeliveryMethod] = mapped_column(
        Enum(ReportDeliveryMethod, name="reportdeliverymethod", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=ReportDeliveryMethod.EMAIL,
        server_default="email",
    )
    # List of email addresses; the API requires at least one when delivery_method is email.
    recipients: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # IANA name, e.g. "Asia/Kolkata"; validated in the API.
    timezone: Mapped[str] = mapped_column(String(50), nullable=False, server_default="UTC")
    # RESTRICT so a connector in use can't be deleted.
    delivery_connector_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("connectors.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        # Unique among active templates only, so a retired template's name can be reused.
        Index(
            "uix_report_templates_org_id_name_active",
            "org_id",
            "name",
            unique=True,
            postgresql_where=text("is_active"),
        ),
        # Postgres doesn't index foreign keys automatically.
        Index("ix_report_templates_delivery_connector_id", "delivery_connector_id"),
        CheckConstraint(
            "delivery_method <> 's3' OR delivery_connector_id IS NOT NULL",
            name="ck_report_templates_s3_needs_connector",
        ),
        CheckConstraint(
            f"org_id BETWEEN {ORG_ID_MIN} AND {ORG_ID_MAX}",
            name="ck_report_templates_org_id_10_digits",
        ),
    )
