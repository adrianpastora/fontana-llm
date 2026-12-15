"""Decision settings, question registry, calibration samples and job queue.

Revision ID: 0024
Revises: 0023
"""
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0024"
down_revision: Union[str, None] = "0023"
branch_labels = None
depends_on = None


def _now():
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "decision_settings",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("chain", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("shadow_rate", sa.Numeric, nullable=False, server_default="0.10"),
        sa.Column("shadow_target", sa.Integer, nullable=False, server_default="500"),
        sa.Column("shadow_maintenance_rate", sa.Numeric, nullable=False, server_default="0.01"),
        sa.Column("shadow_max_share", sa.Numeric, nullable=False, server_default="0.5"),
        sa.Column("shadow_daily_cap", sa.Integer, nullable=False, server_default="1000"),
        sa.Column("approve_min_n", sa.Integer, nullable=False, server_default="200"),
        sa.Column("approve_min_rank_corr", sa.Numeric, nullable=False, server_default="0.8"),
        sa.Column("approve_min_agreement", sa.Numeric, nullable=False, server_default="0.85"),
        sa.Column("max_agreement_drop", sa.Numeric, nullable=False, server_default="0.03"),
        sa.Column("paid_calibration_cap_usd", sa.Numeric, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
    )

    op.create_table(
        "decision_questions",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("last_id", sa.Text, nullable=False),
        sa.Column("profile", sa.Text, nullable=True),
        sa.Column("instructions", sa.Text, nullable=True),
        sa.Column("criteria", JSONB, nullable=True),
        sa.Column("cut_points", JSONB, nullable=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("request_count", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("superseded_by", sa.Text, nullable=True),
        sa.PrimaryKeyConstraint("user_id", "fingerprint"),
    )
    op.create_index("ix_decision_questions_last", "decision_questions", ["user_id", "last_id", "profile"])

    op.create_table(
        "decision_samples",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("reference_model", sa.Text, nullable=False),
        sa.Column("candidate_model", sa.Text, nullable=False),
        sa.Column("ref_answer", JSONB, nullable=False),
        sa.Column("cand_answer", JSONB, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("holdout", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
    )
    op.create_index(
        "ix_decision_samples_pair", "decision_samples",
        ["user_id", "fingerprint", "reference_model", "candidate_model", sa.text("created_at DESC")],
    )

    op.create_table(
        "decision_batches",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer, nullable=False, server_default="0"),
    )

    op.create_table(
        "decision_jobs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("payload", JSONB, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.Text, nullable=True),
        sa.Column("dedupe_key", sa.Text, nullable=True),
        sa.Column("batch_id", sa.BigInteger, nullable=True),
        sa.Column("result", JSONB, nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_decision_jobs_status_run", "decision_jobs", ["status", "run_after"])
    op.create_index(
        "uq_decision_jobs_dedupe", "decision_jobs", ["user_id", "dedupe_key"],
        unique=True, postgresql_where=sa.text("status IN ('queued','running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_decision_jobs_dedupe", table_name="decision_jobs")
    op.drop_index("ix_decision_jobs_status_run", table_name="decision_jobs")
    op.drop_table("decision_jobs")
    op.drop_table("decision_batches")
    op.drop_index("ix_decision_samples_pair", table_name="decision_samples")
    op.drop_table("decision_samples")
    op.drop_index("ix_decision_questions_last", table_name="decision_questions")
    op.drop_table("decision_questions")
    op.drop_table("decision_settings")
