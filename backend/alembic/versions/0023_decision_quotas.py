"""Per-kind quotas, daily budget and shadow reservation for decision models.

- rate_events.kind / shadow; provider_stats.kind (PK gains kind)
- usage_events.budget_units, user_providers.extra_encrypted
- provider_budget_usage (daily UTC budget per user/provider)
- freeai_try_reserve gains p_kind; new freeai_try_reserve_shadow and
  freeai_try_reserve_budget.

Revision ID: 0023
Revises: 0022
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: Union[str, None] = "0022"
branch_labels = None
depends_on = None


_RESERVE_V0014 = """
CREATE OR REPLACE FUNCTION freeai_try_reserve(
    p_user_id INTEGER,
    p_name TEXT,
    p_rpm INTEGER,
    p_rpd INTEGER
) RETURNS BIGINT AS $$
DECLARE
    v_now DOUBLE PRECISION := EXTRACT(EPOCH FROM NOW());
    v_minute_count INTEGER;
    v_day_count INTEGER;
    v_id BIGINT;
    v_quarantined DOUBLE PRECISION;
    v_healthy BOOLEAN;
BEGIN
    SELECT quarantined_until, healthy INTO v_quarantined, v_healthy
    FROM provider_stats
    WHERE user_id = p_user_id AND provider_name = p_name
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO provider_stats (user_id, provider_name)
        VALUES (p_user_id, p_name)
        ON CONFLICT (user_id, provider_name) DO NOTHING;
        v_quarantined := 0;
        v_healthy := TRUE;
    END IF;

    IF v_quarantined > v_now THEN
        RETURN NULL;
    END IF;
    IF NOT v_healthy AND v_quarantined = 0 THEN
        RETURN NULL;
    END IF;

    IF p_rpm IS NOT NULL THEN
        SELECT COUNT(*) INTO v_minute_count FROM rate_events
            WHERE user_id = p_user_id
              AND provider_name = p_name
              AND occurred_at >= v_now - 60;
        IF v_minute_count >= p_rpm THEN
            RETURN NULL;
        END IF;
    END IF;
    IF p_rpd IS NOT NULL THEN
        SELECT COUNT(*) INTO v_day_count FROM rate_events
            WHERE user_id = p_user_id
              AND provider_name = p_name
              AND occurred_at >= v_now - 86400;
        IF v_day_count >= p_rpd THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO rate_events (user_id, provider_name, occurred_at)
    VALUES (p_user_id, p_name, v_now)
    RETURNING id INTO v_id;
    RETURN v_id;
END;
$$ LANGUAGE plpgsql;
"""

_RESERVE_V0023 = """
CREATE OR REPLACE FUNCTION freeai_try_reserve(
    p_user_id INTEGER,
    p_name TEXT,
    p_rpm INTEGER,
    p_rpd INTEGER,
    p_kind TEXT DEFAULT 'chat'
) RETURNS BIGINT AS $$
DECLARE
    v_now DOUBLE PRECISION := EXTRACT(EPOCH FROM NOW());
    v_minute_count INTEGER;
    v_day_count INTEGER;
    v_id BIGINT;
    v_quarantined DOUBLE PRECISION;
    v_healthy BOOLEAN;
BEGIN
    SELECT quarantined_until, healthy INTO v_quarantined, v_healthy
    FROM provider_stats
    WHERE user_id = p_user_id AND provider_name = p_name AND kind = p_kind
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO provider_stats (user_id, provider_name, kind)
        VALUES (p_user_id, p_name, p_kind)
        ON CONFLICT (user_id, provider_name, kind) DO NOTHING;
        v_quarantined := 0;
        v_healthy := TRUE;
    END IF;

    IF v_quarantined > v_now THEN
        RETURN NULL;
    END IF;
    IF NOT v_healthy AND v_quarantined = 0 THEN
        RETURN NULL;
    END IF;

    IF p_rpm IS NOT NULL THEN
        SELECT COUNT(*) INTO v_minute_count FROM rate_events
            WHERE user_id = p_user_id
              AND provider_name = p_name
              AND kind = p_kind
              AND occurred_at >= v_now - 60;
        IF v_minute_count >= p_rpm THEN
            RETURN NULL;
        END IF;
    END IF;
    IF p_rpd IS NOT NULL THEN
        SELECT COUNT(*) INTO v_day_count FROM rate_events
            WHERE user_id = p_user_id
              AND provider_name = p_name
              AND kind = p_kind
              AND occurred_at >= v_now - 86400;
        IF v_day_count >= p_rpd THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO rate_events (user_id, provider_name, kind, occurred_at)
    VALUES (p_user_id, p_name, p_kind, v_now)
    RETURNING id INTO v_id;
    RETURN v_id;
END;
$$ LANGUAGE plpgsql;
"""

_SHADOW = """
CREATE OR REPLACE FUNCTION freeai_try_reserve_shadow(
    p_user_id INTEGER,
    p_name TEXT,
    p_kind TEXT,
    p_rpm INTEGER,
    p_rpd INTEGER,
    p_max_share NUMERIC,
    p_daily_cap INTEGER
) RETURNS BIGINT AS $$
DECLARE
    v_now DOUBLE PRECISION := EXTRACT(EPOCH FROM NOW());
    v_minute_count INTEGER;
    v_real INTEGER;
    v_shadow INTEGER;
    v_id BIGINT;
    v_quarantined DOUBLE PRECISION;
    v_healthy BOOLEAN;
BEGIN
    SELECT quarantined_until, healthy INTO v_quarantined, v_healthy
    FROM provider_stats
    WHERE user_id = p_user_id AND provider_name = p_name AND kind = p_kind
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO provider_stats (user_id, provider_name, kind)
        VALUES (p_user_id, p_name, p_kind)
        ON CONFLICT (user_id, provider_name, kind) DO NOTHING;
        SELECT quarantined_until, healthy INTO v_quarantined, v_healthy
        FROM provider_stats
        WHERE user_id = p_user_id AND provider_name = p_name AND kind = p_kind
        FOR UPDATE;
    END IF;

    IF v_quarantined > v_now THEN
        RETURN NULL;
    END IF;
    IF NOT v_healthy AND v_quarantined = 0 THEN
        RETURN NULL;
    END IF;

    SELECT COUNT(*) FILTER (WHERE shadow), COUNT(*) FILTER (WHERE NOT shadow)
        INTO v_shadow, v_real
    FROM rate_events
    WHERE user_id = p_user_id AND provider_name = p_name AND kind = p_kind
      AND occurred_at >= v_now - 86400;

    IF v_shadow >= p_daily_cap THEN
        RETURN NULL;
    END IF;
    IF p_rpd IS NOT NULL THEN
        IF v_shadow >= p_max_share * (p_rpd - v_real) THEN
            RETURN NULL;
        END IF;
    END IF;
    IF p_rpm IS NOT NULL THEN
        SELECT COUNT(*) INTO v_minute_count FROM rate_events
            WHERE user_id = p_user_id AND provider_name = p_name
              AND kind = p_kind AND occurred_at >= v_now - 60;
        IF v_minute_count >= p_rpm THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO rate_events (user_id, provider_name, kind, shadow, occurred_at)
    VALUES (p_user_id, p_name, p_kind, TRUE, v_now)
    RETURNING id INTO v_id;
    RETURN v_id;
END;
$$ LANGUAGE plpgsql;
"""

_BUDGET = """
CREATE OR REPLACE FUNCTION freeai_try_reserve_budget(
    p_user_id INTEGER,
    p_name TEXT,
    p_units BIGINT,
    p_limit BIGINT,
    p_shadow BOOLEAN,
    p_max_share NUMERIC
) RETURNS BOOLEAN AS $$
DECLARE
    v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
    v_units BIGINT;
    v_shadow BIGINT;
BEGIN
    INSERT INTO provider_budget_usage (user_id, provider_name, day_utc)
    VALUES (p_user_id, p_name, v_day)
    ON CONFLICT (user_id, provider_name, day_utc) DO NOTHING;

    SELECT units, shadow_units INTO v_units, v_shadow
    FROM provider_budget_usage
    WHERE user_id = p_user_id AND provider_name = p_name AND day_utc = v_day
    FOR UPDATE;

    IF v_units + p_units > p_limit THEN
        RETURN FALSE;
    END IF;
    IF p_shadow AND v_shadow + p_units > p_max_share * (p_limit - (v_units - v_shadow)) THEN
        RETURN FALSE;
    END IF;

    UPDATE provider_budget_usage
    SET units = units + p_units,
        shadow_units = shadow_units + CASE WHEN p_shadow THEN p_units ELSE 0 END
    WHERE user_id = p_user_id AND provider_name = p_name AND day_utc = v_day;
    RETURN TRUE;
END;
$$ LANGUAGE plpgsql;
"""


def _pk_name(table: str) -> str:
    return (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = CAST(:t AS regclass) AND contype = 'p'"
            ),
            {"t": table},
        )
        .scalar_one()
    )


def upgrade() -> None:
    op.add_column("rate_events", sa.Column("kind", sa.Text, nullable=False, server_default="chat"))
    op.add_column("rate_events", sa.Column("shadow", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("provider_stats", sa.Column("kind", sa.Text, nullable=False, server_default="chat"))
    pk = _pk_name("provider_stats")
    op.drop_constraint(pk, "provider_stats", type_="primary")
    op.create_primary_key(pk, "provider_stats", ["user_id", "provider_name", "kind"])
    op.add_column("usage_events", sa.Column("budget_units", sa.Integer, nullable=True))
    op.add_column("user_providers", sa.Column("extra_encrypted", sa.Text, nullable=True))

    op.create_table(
        "provider_budget_usage",
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("provider_name", sa.String(64), nullable=False),
        sa.Column("day_utc", sa.Date, nullable=False),
        sa.Column("units", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("shadow_units", sa.BigInteger, nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("user_id", "provider_name", "day_utc"),
    )

    op.execute("DROP FUNCTION IF EXISTS freeai_try_reserve(INTEGER, TEXT, INTEGER, INTEGER)")
    op.execute(_RESERVE_V0023)
    op.execute(_SHADOW)
    op.execute(_BUDGET)


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS freeai_try_reserve_budget(INTEGER, TEXT, BIGINT, BIGINT, BOOLEAN, NUMERIC)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS freeai_try_reserve_shadow(INTEGER, TEXT, TEXT, INTEGER, INTEGER, NUMERIC, INTEGER)"
    )
    op.execute("DROP FUNCTION IF EXISTS freeai_try_reserve(INTEGER, TEXT, INTEGER, INTEGER, TEXT)")
    op.drop_table("provider_budget_usage")
    op.drop_column("user_providers", "extra_encrypted")
    op.drop_column("usage_events", "budget_units")

    # Non-chat stats rows would collide on the narrower PK: drop them first.
    op.execute("DELETE FROM provider_stats WHERE kind <> 'chat'")
    pk = _pk_name("provider_stats")
    op.drop_constraint(pk, "provider_stats", type_="primary")
    op.create_primary_key(pk, "provider_stats", ["user_id", "provider_name"])
    op.drop_column("provider_stats", "kind")
    op.execute("DELETE FROM rate_events WHERE kind <> 'chat' OR shadow")
    op.drop_column("rate_events", "shadow")
    op.drop_column("rate_events", "kind")
    op.execute(_RESERVE_V0014)
