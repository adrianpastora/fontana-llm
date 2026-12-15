"""Daily (UTC) provider budget accounting, atomic in Postgres.

Backed by ``freeai_try_reserve_budget`` and the ``provider_budget_usage``
table. "Today" is always the UTC calendar day.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class BudgetRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def try_reserve(
        self,
        user_id: int,
        provider: str,
        units: int,
        limit: int,
        *,
        shadow: bool = False,
        max_share: float = 1.0,
    ) -> bool:
        """Atomically add ``units`` to today's usage if within ``limit``.

        Shadow traffic must also fit within ``max_share`` of what real traffic
        leaves free."""
        result = await self.session.execute(
            text(
                "SELECT freeai_try_reserve_budget("
                "CAST(:uid AS INTEGER), :p, CAST(:units AS BIGINT), "
                "CAST(:lim AS BIGINT), :shadow, CAST(:share AS NUMERIC))"
            ),
            {
                "uid": user_id, "p": provider, "units": units, "lim": limit,
                "shadow": shadow, "share": max_share,
            },
        )
        return bool(result.scalar_one())

    async def adjust(
        self,
        user_id: int,
        provider: str,
        day_utc: dt.date,
        delta_units: int,
        *,
        shadow: bool = False,
    ) -> None:
        """Correct an estimate to the real cost; delta may be negative.
        Counters never go below 0."""
        await self.session.execute(
            text(
                "UPDATE provider_budget_usage SET "
                "units = GREATEST(0, units + :d), "
                "shadow_units = CASE WHEN :shadow "
                "THEN GREATEST(0, shadow_units + :d) ELSE shadow_units END "
                "WHERE user_id = :uid AND provider_name = :p AND day_utc = :day"
            ),
            {"d": delta_units, "shadow": shadow, "uid": user_id, "p": provider, "day": day_utc},
        )

    async def used_today(self, user_id: int, provider: str) -> tuple[int, int]:
        """Return (units, shadow_units) for the current UTC day."""
        result = await self.session.execute(
            text(
                "SELECT units, shadow_units FROM provider_budget_usage "
                "WHERE user_id = :uid AND provider_name = :p "
                "AND day_utc = (NOW() AT TIME ZONE 'UTC')::date"
            ),
            {"uid": user_id, "p": provider},
        )
        row = result.one_or_none()
        return (int(row[0]), int(row[1])) if row else (0, 0)
