import uuid
import enum
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Enum, ForeignKey, Index, Integer, String, Text, desc, func, text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB, TIMESTAMP

from app.database_app import BaseApp
from app.org_id import ORG_ID_MAX, ORG_ID_MIN


class ReportRunStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    RETRYING = "retrying"


class ReportRun(BaseApp):

    __tablename__ = "report_runs"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("clients.id"), nullable=False)
    report_template_id: Mapped[uuid.UUID] = mapped_column(PG_UUID, ForeignKey("report_templates.id", ondelete="RESTRICT"), nullable=False)
    # Null means an on-demand run.
    report_schedule_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("report_schedules.id", ondelete="RESTRICT"), nullable=True)
    # The fire time (UTC) this run was created for; null for on-demand runs.
    scheduled_for: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    triggered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[ReportRunStatus] = mapped_column(
        Enum(ReportRunStatus, name="reportrunstatus", values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=ReportRunStatus.PENDING,
        server_default="pending",
    )
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Generic text only; full errors go to the logs.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Copy of the template taken when the run is created.
    template_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    file_s3_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_report_runs_status_created_at", "status", "created_at"),
        Index("ix_report_runs_org_id_created_at", "org_id", desc("created_at")),
        # Serves "this org's failed runs, newest first".
        Index("ix_report_runs_org_id_status_created_at", "org_id", "status", desc("created_at")),
        Index("ix_report_runs_report_template_id", "report_template_id"),
        Index("ix_report_runs_report_schedule_id", "report_schedule_id"),
        # One run per schedule fire time; on-demand runs are exempt.
        Index(
            "uix_report_runs_schedule_scheduled_for",
            "report_schedule_id",
            "scheduled_for",
            unique=True,
            postgresql_where=text("report_schedule_id IS NOT NULL"),
        ),
        CheckConstraint(
            f"org_id BETWEEN {ORG_ID_MIN} AND {ORG_ID_MAX}",
            name="ck_report_runs_org_id_10_digits",
        ),
        # A scheduled run always has a fire time, and an on-demand run never does.
        CheckConstraint(
            "(report_schedule_id IS NULL) = (scheduled_for IS NULL)",
            name="ck_report_runs_schedule_matches_scheduled_for",
        ),
    )
