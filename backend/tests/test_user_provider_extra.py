"""Encrypted extra credentials on user_providers + BaseProvider.extra."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.auth import CurrentUser
from app.db.models import UserProviderRow
from app.main import app
from app.repositories.user_provider_repo import UserProviderRepository
from app.security import get_current_user


async def _raw_row(session, uid, name):
    return (await session.execute(
        select(UserProviderRow).where(
            UserProviderRow.user_id == uid, UserProviderRow.provider_name == name)
    )).scalar_one()


@pytest.mark.asyncio
async def test_extra_roundtrip_encrypted(seeded_session, regular_user):
    session, uid = seeded_session, regular_user.id
    repo = UserProviderRepository(session)
    await repo.upsert(uid, "cloudflare", api_key="t", extra={"account_id": "abc123def456"})
    await session.commit()
    row = await _raw_row(session, uid, "cloudflare")
    assert row.extra_encrypted and "abc123" not in row.extra_encrypted
    assert (await repo.get(uid, "cloudflare")).extra == {"account_id": "abc123def456"}


@pytest.mark.asyncio
async def test_extra_untouched_when_omitted_and_cleared_by_empty(seeded_session, regular_user):
    session, uid = seeded_session, regular_user.id
    repo = UserProviderRepository(session)
    await repo.upsert(uid, "cloudflare", api_key="t", extra={"account_id": "abc123def456"})
    await repo.upsert(uid, "cloudflare", api_key="t2")
    dto = await repo.get(uid, "cloudflare")
    assert dto.api_key == "t2" and dto.extra == {"account_id": "abc123def456"}
    await repo.upsert(uid, "cloudflare", extra={})
    assert (await repo.get(uid, "cloudflare")).extra in (None, {})


@pytest_asyncio.fixture
async def client(seeded_session, sessionmaker, regular_user):
    app.state.sessionmaker = sessionmaker
    from app.orchestrator import Orchestrator
    app.state.orchestrator = Orchestrator()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id=regular_user.id, username="testuser", role="user")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_current_user, None)
    await app.state.orchestrator.aclose()


@pytest.mark.asyncio
async def test_patch_masks_extra(client):
    r = await client.patch("/api/me/providers/cloudflare",
                           json={"api_key": "t", "extra": {"account_id": "abc123def456"}})
    assert r.status_code == 200, r.text
    assert r.json()["extra"]["account_id"] != "abc123def456"
    items = (await client.get("/api/me/providers")).json()
    item = next(i for i in items if i["provider_name"] == "cloudflare")
    assert item["extra"]["account_id"] != "abc123def456"


def test_base_provider_accepts_extra():
    from app.providers.groq_provider import GroqProvider
    assert GroqProvider(api_key="k", extra={"a": "b"}).extra == {"a": "b"}
    assert GroqProvider(api_key="k").extra == {}


@pytest.mark.asyncio
async def test_base_decide_not_implemented():
    from app.providers.base import BaseProvider
    p = BaseProvider(api_key="k")
    assert p.supports_decisions is False
    with pytest.raises(NotImplementedError):
        await p.decide(None, "m", None)


async def _quarantine(session, uid, name, kind):
    import time
    from app.db.models import ProviderStatsRow
    session.add(ProviderStatsRow(
        user_id=uid, provider_name=name, kind=kind, healthy=False, consecutive_failures=3,
        last_error="clave rechazada", last_error_kind="auth", quarantined_until=time.time() + 86400))
    await session.commit()


async def _stats(sessionmaker, uid, name):
    from app.db.models import ProviderStatsRow
    async with sessionmaker() as s:
        rows = (await s.execute(select(ProviderStatsRow).where(
            ProviderStatsRow.user_id == uid, ProviderStatsRow.provider_name == name))).scalars().all()
        return {r.kind: (r.healthy, r.quarantined_until) for r in rows}


@pytest.mark.asyncio
async def test_new_key_clears_decision_quarantine(client, seeded_session, sessionmaker, regular_user):
    """A decision AUTH quarantine must not outlive the fixed key."""
    await _quarantine(seeded_session, regular_user.id, "cloudflare", "decision")
    r = await client.patch("/api/me/providers/cloudflare", json={"api_key": "new"})
    assert r.status_code == 200, r.text
    assert await _stats(sessionmaker, regular_user.id, "cloudflare") == {"decision": (True, 0.0)}


@pytest.mark.asyncio
async def test_reset_health_all_kinds(seeded_session, sessionmaker, regular_user):
    from app.repositories.rate_repo import RateRepository
    uid = regular_user.id
    await _quarantine(seeded_session, uid, "openrouter", "chat")
    await _quarantine(seeded_session, uid, "openrouter", "decision")
    await RateRepository(seeded_session).reset_health_all_kinds(uid, "openrouter")
    await seeded_session.commit()
    assert await _stats(sessionmaker, uid, "openrouter") == {
        "chat": (True, 0.0), "decision": (True, 0.0)}
