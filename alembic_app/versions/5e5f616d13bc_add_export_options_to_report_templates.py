"""add export options to report_templates

Revision ID: 5e5f616d13bc
Revises: 47c29e895efc
Create Date: 2026-12-19 20:04:31.930330

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM


# revision identifiers, used by Alembic.
revision: str = '5e5f616d13bc'
down_revision: Union[str, Sequence[str], None] = '47c29e895efc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


export_format_enum = ENUM('csv', 'xlsx', name='reportexportformat', create_type=False)
delivery_method_enum = ENUM('email', 's3', name='reportdeliverymethod', create_type=False)


def upgrade() -> None:
    """Upgrade schema."""
    # add_column does not create enum types, so create them explicitly first.
    bind = op.get_bind()
    ENUM('csv', 'xlsx', name='reportexportformat').create(bind, checkfirst=True)
    ENUM('email', 's3', name='reportdeliverymethod').create(bind, checkfirst=True)

    op.add_column('report_templates', sa.Column('export_format', export_format_enum, server_default='csv', nullable=False))
    op.add_column('report_templates', sa.Column('package_as_zip', sa.Boolean(), server_default=sa.text('true'), nullable=False))
    op.add_column('report_templates', sa.Column('delivery_method', delivery_method_enum, server_default='email', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('report_templates', 'delivery_method')
    op.drop_column('report_templates', 'package_as_zip')
    op.drop_column('report_templates', 'export_format')

    bind = op.get_bind()
    ENUM(name='reportdeliverymethod').drop(bind, checkfirst=True)
    ENUM(name='reportexportformat').drop(bind, checkfirst=True)
