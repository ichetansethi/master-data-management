import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Index, String, func, text, true
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB, TIMESTAMP

from app.database_app import BaseApp
from app.org_id import ORG_ID_MAX, ORG_ID_MIN


class ReportSchedule(BaseApp):

    __tablename__ = "report_schedules"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("clients.id"), nullable=False)
    report_template_id: Mapped[uuid.UUID] = mapped_column(PG_UUID, ForeignKey("report_templates.id", ondelete="RESTRICT"), nullable=False)
    cron_expression: Mapped[str] = mapped_column(String(100), nullable=False)
    # IANA name, e.g. "Asia/Kolkata".
    timezone: Mapped[str] = mapped_column(String(50), nullable=False, server_default="UTC")
    # List of email addresses.
    recipients: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    last_run_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Stored in UTC.
    next_run_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        # The scheduler's "what is due" scan only looks at active schedules.
        Index(
            "ix_report_schedules_next_run_at_active",
            "next_run_at",
            postgresql_where=text("is_active"),
        ),
        # Postgres doesn't index foreign keys automatically.
        Index("ix_report_schedules_report_template_id", "report_template_id"),
        CheckConstraint(
            f"org_id BETWEEN {ORG_ID_MIN} AND {ORG_ID_MAX}",
            name="ck_report_schedules_org_id_10_digits",
        ),
    )
