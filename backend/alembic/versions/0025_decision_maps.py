"""Versioned calibration maps and approvals for decision models.

Revision ID: 0025
Revises: 0024
"""
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0025"
down_revision: Union[str, None] = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "decision_maps",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("reference_model", sa.Text, nullable=False),
        sa.Column("candidate_model", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("knots", JSONB, nullable=False),
        sa.Column("metrics", JSONB, nullable=False),
        sa.Column("n_samples", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("user_id", "fingerprint", "reference_model", "candidate_model", "version",
                            name="uq_decision_maps_version"),
    )
    op.create_table(
        "decision_approvals",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("reference_model", sa.Text, nullable=False),
        sa.Column("candidate_model", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("map_version", sa.Integer, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("updated_by", sa.Text, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("user_id", "fingerprint", "reference_model", "candidate_model"),
        sa.CheckConstraint("state IN ('approved','suspended','revoked')", name="ck_decision_approvals_state"),
    )


def downgrade() -> None:
    op.drop_table("decision_approvals")
    op.drop_table("decision_maps")
