"""merge cs_workbench and module_permissions heads

Revision ID: a5ffa2e369d7
Revises: d1c261208f17, f3e261209f18
Create Date: 2026-12-10 09:04:38.709455

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a5ffa2e369d7'
down_revision: Union[str, Sequence[str], None] = ('d1c261208f17', 'f3e261209f18')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
