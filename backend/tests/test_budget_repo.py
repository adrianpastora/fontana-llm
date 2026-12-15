"""Daily UTC budget accounting."""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import text

from app.repositories.budget_repo import BudgetRepository

P = "cloudflare"


@pytest.mark.asyncio
async def test_budget_atomic_and_utc_day(session):
    repo = BudgetRepository(session)
    today = dt.datetime.now(dt.timezone.utc).date()
    yesterday = today - dt.timedelta(days=1)
    await session.execute(
        text(
            "INSERT INTO provider_budget_usage (user_id, provider_name, day_utc, units, shadow_units) "
            "VALUES (1, :p, :d, 100, 0)"
        ),
        {"p": P, "d": yesterday},
    )
    assert await repo.used_today(1, P) == (0, 0)
    assert await repo.try_reserve(1, P, 60, 100) is True
    assert await repo.try_reserve(1, P, 50, 100) is False
    await repo.adjust(1, P, today, -20)
    assert await repo.used_today(1, P) == (40, 0)
    assert await repo.try_reserve(1, P, 50, 100) is True
    assert await repo.used_today(1, P) == (90, 0)
    # yesterday's row untouched
    y = (await session.execute(
        text("SELECT units FROM provider_budget_usage WHERE day_utc = :d"), {"d": yesterday}
    )).scalar_one()
    assert y == 100


@pytest.mark.asyncio
async def test_budget_adjust_never_negative(session):
    repo = BudgetRepository(session)
    today = dt.datetime.now(dt.timezone.utc).date()
    assert await repo.try_reserve(1, P, 10, 100, shadow=True) is True
    await repo.adjust(1, P, today, -999, shadow=True)
    assert await repo.used_today(1, P) == (0, 0)


@pytest.mark.asyncio
async def test_budget_shadow_share(session):
    repo = BudgetRepository(session)
    assert await repo.try_reserve(1, P, 40, 100) is True  # real 40
    # shadow allowed up to 0.5 * (100 - 40) = 30
    assert await repo.try_reserve(1, P, 30, 100, shadow=True, max_share=0.5) is True
    assert await repo.try_reserve(1, P, 1, 100, shadow=True, max_share=0.5) is False
    assert await repo.used_today(1, P) == (70, 30)
