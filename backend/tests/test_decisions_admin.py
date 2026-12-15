"""``POST /api/decisions/providers/{name}/test`` and catalog exposure."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.auth import CurrentUser
from app.main import app
from app.providers.base import ErrorKind, ProviderError
from app.repositories.user_provider_repo import UserProviderRepository
from app.security import get_current_user

from .decision_fakes import FakeState, fake_decision_registry  # noqa: F401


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


async def _key(session, uid, name, **kw):
    await UserProviderRepository(session).upsert(uid, name, api_key=f"key-{name}", **kw)
    await session.commit()


@pytest.mark.asyncio
async def test_provider_test_ok(client, seeded_session, regular_user, fake_decision_registry):
    # typesafe is paid-only: the test must still reach it.
    await _key(seeded_session, regular_user.id, "typesafe")
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True, j
    assert j["model"] == "jev-1.14"
    assert isinstance(j["latency_ms"], int)
    assert j["message"] == "clave válida, modelo jev-1.14 responde"
    call = fake_decision_registry.calls_to("typesafe")[0]
    assert call.req.state == "FreeAI test"
    assert [q.type for q in call.req.questions.values()] == ["noul"]


@pytest.mark.asyncio
async def test_provider_test_uses_users_extra(client, seeded_session, regular_user,
                                              fake_decision_registry):
    await _key(seeded_session, regular_user.id, "cloudflare", extra={"account_id": "acc"})
    r = await client.post("/api/decisions/providers/cloudflare/test")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["model"] == "clef-flash"


@pytest.mark.asyncio
async def test_provider_test_auth_error_reported(client, seeded_session, regular_user,
                                                 fake_decision_registry):
    await _key(seeded_session, regular_user.id, "typesafe")
    fake_decision_registry.on(
        "typesafe", ProviderError("typesafe", "clave rechazada", kind=ErrorKind.AUTH, status=401))
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False and j["error_kind"] == "auth"
    assert j["message"]
    assert "key-typesafe" not in r.text


@pytest.mark.asyncio
async def test_provider_test_no_key_404(client, fake_decision_registry):
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_provider_test_not_a_decision_provider_404(client, seeded_session, regular_user):
    await _key(seeded_session, regular_user.id, "groq")
    r = await client.post("/api/decisions/providers/groq/test")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_catalog_endpoint_exposes_kinds(client):
    items = (await client.get("/api/me/providers/catalog")).json()
    by = {i["name"]: i for i in items}
    assert by["cloudflare"]["kinds"] == ["decision"]
    assert by["cloudflare"]["extra_fields"] == ["account_id"]
    assert by["groq"]["kinds"] == ["chat"]
