"""index report_runs by org and status

Revision ID: 9f3a1c7d2b40
Revises: e753cfb04e8b
Create Date: 2027-01-01 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '9f3a1c7d2b40'
down_revision: Union[str, Sequence[str], None] = 'e753cfb04e8b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NAME = 'ix_report_runs_org_id_status_created_at'


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(NAME, 'report_runs', ['org_id', 'status', sa.text('created_at DESC')])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(NAME, table_name='report_runs')
