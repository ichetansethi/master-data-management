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
        CheckConstraint(
            f"org_id BETWEEN {ORG_ID_MIN} AND {ORG_ID_MAX}",
            name="ck_report_templates_org_id_10_digits",
        ),
    )
