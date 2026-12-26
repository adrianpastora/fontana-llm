"""The official TypeSafe SDK (typesafe-sdk, import ``typesafe_sdk``) against
Fontana's ``/typesafe`` gateway over an in-process ASGI transport.

The SDK builds on httpx2, which ships its own ASGITransport. Providers are
fakes; this checks request shape, typed responses, models and the 503.
"""
from __future__ import annotations

import pytest
import pytest_asyncio

# Optional: see requirements-sdk.txt.
httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("typesafe_sdk")

from typesafe_sdk import (  # noqa: E402
    AsyncTypeSafeClient, Choice, Noul, RetryPolicy, Score, TypeSafeAPIError,
    TypeSafeBadRequestError,
)

from app.main import app  # noqa: E402
from app.providers.base import ErrorKind, ProviderError  # noqa: E402
from app.repositories import ClientRepository  # noqa: E402
from app.repositories.user_provider_repo import UserProviderRepository  # noqa: E402
from app.repositories.user_repo import UserRepository  # noqa: E402

from .decision_fakes import fake_decision_registry  # noqa: E402,F401


@pytest_asyncio.fixture
async def sdk(seeded_session, sessionmaker):
    uid = (await UserRepository(seeded_session).find_by_username("testadmin")).id
    repo = UserProviderRepository(seeded_session)
    await repo.upsert(uid, "typesafe", api_key="k1")
    await repo.upsert(uid, "openrouter", api_key="k2")
    _, raw = await ClientRepository(seeded_session).create("sdk", user_id=uid, rpm_limit=600)
    await seeded_session.commit()
    app.state.sessionmaker = sessionmaker
    from app.orchestrator import Orchestrator
    app.state.orchestrator = Orchestrator()
    client = AsyncTypeSafeClient(
        api_key=raw, base_url="http://test/typesafe",
        transport=httpx2.ASGITransport(app=app),
        retry=RetryPolicy(max_retries=0),
    )
    yield client
    await client.aclose()
    await app.state.orchestrator.aclose()


QUESTIONS = {
    "billing": Noul(instructions="Is this about billing?"),
    "tone": Choice(instructions="What is the tone?", criteria={"calm": None, "angry": None}),
    "urgency": Score(instructions="How urgent?", criteria=["low", "mid", "high"]),
}


@pytest.mark.asyncio
async def test_sdk_system_one_typed_response(sdk, fake_decision_registry):
    res = await sdk.system_one("I was charged twice.", QUESTIONS, model="jev-latest")
    assert 0 <= res.nouls["billing"].noul <= 1
    assert res.choices["tone"].choice in {"calm", "angry"}
    assert set(res.scores) == {"urgency"}
    assert res.model == "jev-1.14"
    assert res.usage.input_tokens == 100
    sent = fake_decision_registry.calls[0].req
    assert sent.questions["tone"].type == "choice" and "freeai" not in fake_decision_registry.calls[0].body


@pytest.mark.asyncio
async def test_sdk_models_list(sdk, fake_decision_registry):
    res = await sdk.models.list()
    names = {m.name for m in res.models}
    assert {"jev-1.14", "freeai", "freeai-decide"} <= names


@pytest.mark.asyncio
async def test_sdk_503_raises_api_error(sdk, fake_decision_registry):
    for p in ("typesafe", "openrouter"):
        fake_decision_registry.on(p, ProviderError(p, "down", kind=ErrorKind.SERVER_ERROR))
    with pytest.raises(TypeSafeAPIError) as ei:
        await sdk.system_one("x", QUESTIONS, model="jev-1.14")
    assert ei.value.status == 503
    assert ei.value.body["detail"]["message"].startswith("no decision provider")


@pytest.mark.asyncio
async def test_sdk_400_unknown_model(sdk, fake_decision_registry):
    with pytest.raises(TypeSafeBadRequestError):
        await sdk.system_one("x", QUESTIONS, model="nope-9")
