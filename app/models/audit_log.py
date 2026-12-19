import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, desc, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB, TIMESTAMP

from app.database_app import BaseApp
from app.org_id import ORG_ID_MAX, ORG_ID_MIN


class AuditLog(BaseApp):
    """Append-only record of who did what; rows are never updated."""

    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID, primary_key=True, default=uuid.uuid4)
    # Null means a system action.
    user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Null for internal admin actions that have no org.
    org_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("clients.id", ondelete="SET NULL"), nullable=True)
    # One of the constants in app/audit_actions.py.
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(50), nullable=False)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID, nullable=True)
    # Column is "metadata"; the attribute can't use that name because it is reserved on declarative classes.
    event_metadata: Mapped[dict | None] = mapped_column("metadata", JSONB, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_audit_logs_org_id_created_at", "org_id", desc("created_at")),
        Index("ix_audit_logs_resource", "resource_type", "resource_id"),
        Index("ix_audit_logs_user_id_created_at", "user_id", desc("created_at")),
        CheckConstraint(
            f"org_id IS NULL OR org_id BETWEEN {ORG_ID_MIN} AND {ORG_ID_MAX}",
            name="ck_audit_logs_org_id_10_digits",
        ),
    )
