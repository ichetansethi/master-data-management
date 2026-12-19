"""move recipients and timezone to report_templates

Revision ID: e753cfb04e8b
Revises: 5e5f616d13bc
Create Date: 2026-12-19 20:05:23.588080

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e753cfb04e8b'
down_revision: Union[str, Sequence[str], None] = '5e5f616d13bc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


FK_NAME = 'fk_report_templates_delivery_connector_id_connectors'


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('report_templates', sa.Column('recipients', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False))
    op.add_column('report_templates', sa.Column('timezone', sa.String(length=50), server_default='UTC', nullable=False))
    op.add_column('report_templates', sa.Column('delivery_connector_id', sa.UUID(), nullable=True))
    op.create_index('ix_report_templates_delivery_connector_id', 'report_templates', ['delivery_connector_id'], unique=False)
    op.create_foreign_key(FK_NAME, 'report_templates', 'connectors', ['delivery_connector_id'], ['id'], ondelete='RESTRICT')
    op.create_check_constraint('ck_report_templates_s3_needs_connector', 'report_templates', "delivery_method <> 's3' OR delivery_connector_id IS NOT NULL")

    # Copy existing schedule values onto their template before dropping them.
    # A template may have several schedules; the most recently created one wins.
    op.execute("""
        UPDATE report_templates t
        SET recipients = s.recipients, timezone = s.timezone
        FROM (
            SELECT DISTINCT ON (report_template_id) report_template_id, recipients, timezone
            FROM report_schedules
            ORDER BY report_template_id, created_at DESC
        ) s
        WHERE t.id = s.report_template_id
    """)

    op.drop_column('report_schedules', 'timezone')
    op.drop_column('report_schedules', 'recipients')


def downgrade() -> None:
    """Downgrade schema.

    Lossless only when each template has one schedule: per-schedule values are
    recreated from the template, so schedules sharing a template get the same
    recipients and timezone.
    """
    op.add_column('report_schedules', sa.Column('recipients', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('report_schedules', sa.Column('timezone', sa.String(length=50), server_default='UTC', nullable=True))
    op.execute("""
        UPDATE report_schedules s
        SET recipients = t.recipients, timezone = t.timezone
        FROM report_templates t
        WHERE t.id = s.report_template_id
    """)
    op.alter_column('report_schedules', 'recipients', nullable=False)
    op.alter_column('report_schedules', 'timezone', nullable=False)

    op.drop_constraint('ck_report_templates_s3_needs_connector', 'report_templates', type_='check')
    op.drop_constraint(FK_NAME, 'report_templates', type_='foreignkey')
    op.drop_index('ix_report_templates_delivery_connector_id', table_name='report_templates')
    op.drop_column('report_templates', 'delivery_connector_id')
    op.drop_column('report_templates', 'timezone')
    op.drop_column('report_templates', 'recipients')
