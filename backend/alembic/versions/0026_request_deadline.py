"""Maximum time per chat request.

- ``app_config.request_deadline_s`` -- seconds a request may spend across
  providers and models before failing with 504 (0 = no limit).

Revision ID: 0026
Revises: 0025
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: Union[str, None] = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_config",
        sa.Column("request_deadline_s", sa.Float, nullable=False, server_default="90.0"),
    )


def downgrade() -> None:
    op.drop_column("app_config", "request_deadline_s")
