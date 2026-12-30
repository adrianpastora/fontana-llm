"""Failures that must cost one model (or one quick hop), not the request:
retired models, saturated models, per-model quotas, slow and spent providers."""
from __future__ import annotations

import time

import pytest

from app.orchestrator import Orchestrator, _Candidate
from app.providers import catalog
from app.providers.base import (
    ErrorKind,
    ProviderError,
    ProviderResponse,
    StreamChunk,
    classify_status,
    quarantine_seconds_for,
)
from app.repositories import (
    ConfigRepository,
    ProviderConfigDTO,
    RateRepository,
    StrategyRepository,
    UsageRepository,
)
from app.schemas import ChatCompletionRequest, ChatMessage

COHERE_MONTHLY = (
    "You are using a Trial key, which is limited to 1000 API calls / month. "
    "You can continue to use the Trial key for free or upgrade to a Production key"
)


class _Provider:
    """Raises ``errors[model]`` for listed models, answers otherwise."""
    supports_streaming = True

    def __init__(self, name, errors=None):
        self.name = name
        self.errors = errors or {}
        self.called: list = []

    async def complete(self, messages, *, model, temperature, max_tokens, client):
        self.called.append(model)
        if model in self.errors:
            raise self.errors[model]
        return ProviderResponse(content="ok", model=model or "m", provider=self.name)

    async def stream(self, messages, *, model, temperature, max_tokens, client):
        self.called.append(model)
        if model in self.errors:
            raise self.errors[model]
        yield StreamChunk(delta="ok", provider=self.name, model=model or "m", finish_reason="stop")


def _req() -> ChatCompletionRequest:
    return ChatCompletionRequest(messages=[ChatMessage(role="user", content="hi")])


@pytest.fixture
async def orch():
    o = Orchestrator()
    o._RETRY_BACKOFF_S = 0
    yield o
    await o.aclose()


async def _try(orch, prov, max_retries=1, model=None):
    cand = _Candidate(
        name=prov.name, provider=prov, score=1.0,
        config=ProviderConfigDTO(name=prov.name, enabled=True, api_key="x"),
    )
    models = orch._models_for(1, cand, model)
    return await orch._try_models(1, cand, _req(), models, max_retries, explicit_model=model is not None)


# ──────────────── retired models ────────────────


@pytest.mark.parametrize("status,body", [
    (410, "The model 'nvidia/x' has reached its end of life on 2026-12-20."),
    (410, ""),
    (400, "The model 'nvidia/x' has reached its end of life on 2026-12-20."),
])
def test_end_of_life_is_model_unavailable(status, body):
    assert classify_status(status, body) == ErrorKind.MODEL_UNAVAILABLE


def test_catalog_drops_models_the_providers_retired():
    nvidia, openrouter = catalog.CATALOG["nvidia"], catalog.CATALOG["openrouter"]
    gone = {
        "nvidia/nemotron-3-super-120b-a12b", "deepseek-ai/deepseek-v4.1-flash", "openai/gpt-oss-20b",
    }
    assert gone <= set(nvidia.retired_models)
    assert "nvidia/nemotron-3-super-120b-a12b:free" in openrouter.retired_models
    # A user who pinned a dead model lands on the current default.
    assert catalog.model_chain("nvidia", "openai/gpt-oss-20b")[0] == nvidia.default_model


# ──────────────── saturated model ────────────────


def _busy(name, message="This model is currently experiencing high demand."):
    return ProviderError(name, message, kind=ErrorKind.SERVER_ERROR, status=503)


async def test_saturated_model_moves_to_next_without_retrying(orch):
    first, second = catalog.model_chain("gemini", None)[:2]
    prov = _Provider("gemini", {first: _busy("gemini")})
    res = await _try(orch, prov)
    assert res.response is not None
    assert prov.called == [first, second]


async def test_saturated_last_model_still_gets_its_retry(orch):
    prov = _Provider("gemini", {"only": _busy("gemini")})
    res = await _try(orch, prov, model="only")
    assert res.error is not None
    assert prov.called == ["only", "only"]


async def test_other_5xx_still_retries_the_same_model(orch):
    first = catalog.model_chain("gemini", None)[0]
    prov = _Provider("gemini", {
        first: ProviderError("gemini", "internal error", kind=ErrorKind.SERVER_ERROR, status=500),
    })
    await _try(orch, prov)
    assert prov.called == [first, first]


async def test_openrouter_upstream_throttle_costs_one_model(orch):
    """OpenRouter relays a busy upstream as 429 'Provider returned error':
    that is about the model, unlike its own per-account limits."""
    first, second = catalog.model_chain("openrouter", None)[:2]
    prov = _Provider("openrouter", {
        first: ProviderError("openrouter", "Provider returned error",
                             kind=ErrorKind.RATE_LIMITED, status=429),
    })
    res = await _try(orch, prov)
    assert res.response is not None
    assert prov.called == [first, second]
    prov.called.clear()
    await _try(orch, prov)
    assert prov.called == [second]  # remembered


async def test_openrouter_account_limit_still_parks_the_provider(orch):
    first = catalog.model_chain("openrouter", None)[0]
    prov = _Provider("openrouter", {
        first: ProviderError("openrouter", "Rate limit exceeded: free-models-per-min",
                             kind=ErrorKind.RATE_LIMITED, status=429),
    })
    res = await _try(orch, prov)
    assert res.error is not None
    assert prov.called == [first]


# ──────────────── slow / spent provider (Cohere) ────────────────


async def test_timeout_is_not_retried(orch):
    """A second full timeout doubles the wait; the next provider is faster."""
    first = catalog.model_chain("cohere", None)[0]
    prov = _Provider("cohere", {first: ProviderError("cohere", "timeout: ", kind=ErrorKind.NETWORK)})
    res = await _try(orch, prov)
    assert res.error is not None
    assert prov.called == [first]


async def test_connection_error_is_still_retried(orch):
    first = catalog.model_chain("cohere", None)[0]
    prov = _Provider("cohere", {
        first: ProviderError("cohere", "network: connection reset", kind=ErrorKind.NETWORK),
    })
    await _try(orch, prov)
    assert prov.called == [first, first]


def test_monthly_quota_is_set_aside_for_hours():
    assert classify_status(429, COHERE_MONTHLY) == ErrorKind.QUOTA_EXHAUSTED
    err = ProviderError("cohere", COHERE_MONTHLY, kind=ErrorKind.QUOTA_EXHAUSTED, status=429)
    assert quarantine_seconds_for(err) == 6 * 3600


def test_cohere_is_not_tagged_fast():
    assert "fast" not in catalog.CATALOG["cohere"].tags


# ──────────────── tokens per day, per model (Groq) ────────────────


GROQ = catalog.CATALOG["groq"]
GROQ_CHAIN = catalog.model_chain("groq", None)


async def _setup_groq(session, orch, tokens: dict[str, int], user_id=1, age_s=0.0):
    from app.auth import hash_password
    from app.db.models import UsageEventRow
    from app.repositories.user_provider_repo import UserProviderRepository
    from app.repositories.user_repo import UserRepository

    config_repo = ConfigRepository(session)
    fakes = {"groq": _Provider("groq"), "backup": _Provider("backup")}
    for name, weight in (("groq", 5.0), ("backup", 0.1)):
        await config_repo.upsert_provider(ProviderConfigDTO(
            name=name, enabled=True, tags=["fast"], weight=weight,
            tpd_limit=GROQ.tpd_limit if name == "groq" else None,
        ))
    await config_repo.get_app_config()
    await StrategyRepository(session).seed_builtins_if_missing()
    users = UserRepository(session)
    if await users.count() == 0:
        await users.create("testadmin", hash_password("testpass"), role="admin")
        await users.create("other", hash_password("testpass"), role="user")
    repo = UserProviderRepository(session)
    for name in fakes:
        await repo.upsert(1, name, api_key="x", enabled=True)
    for model, n in tokens.items():
        session.add(UsageEventRow(
            occurred_at=time.time() - age_s, provider_name="groq", model=model, strategy="auto",
            outcome="success", latency_ms=1, prompt_tokens=n - 1, completion_tokens=1, user_id=user_id,
        ))
    await session.commit()
    orch._build_provider = lambda dto: fakes.get(dto.name)
    return fakes


def _repos(session):
    from app.repositories.user_provider_repo import UserProviderRepository
    return dict(
        user_id=1, user_provider_repo=UserProviderRepository(session),
        config_repo=ConfigRepository(session), rate_repo=RateRepository(session),
        usage_repo=UsageRepository(session), strategy_repo=StrategyRepository(session),
    )


async def test_groq_total_over_limit_does_not_stop_groq(session, orch):
    """Seen in production: 127K + 47K + 27K = 201K tokens, no model spent."""
    fakes = await _setup_groq(session, orch, dict(zip(GROQ_CHAIN, (127_000, 47_000, 27_000))))
    res = await orch.chat(_req(), **_repos(session))
    assert res.provider == "groq"
    assert fakes["groq"].called == [GROQ_CHAIN[0]]


async def test_groq_skips_only_the_spent_model(session, orch):
    fakes = await _setup_groq(session, orch, {GROQ_CHAIN[0]: 200_000})
    res = await orch.chat(_req(), **_repos(session))
    assert res.provider == "groq"
    assert fakes["groq"].called == [GROQ_CHAIN[1]]


async def test_groq_skips_only_the_spent_model_when_streaming(session, orch):
    fakes = await _setup_groq(session, orch, {GROQ_CHAIN[0]: 200_000})
    chunks = [c async for c in orch.stream(_req(), **_repos(session))]
    assert chunks
    assert fakes["groq"].called == [GROQ_CHAIN[1]]


async def test_groq_is_skipped_once_every_model_is_spent(session, orch):
    fakes = await _setup_groq(session, orch, {m: 200_000 for m in GROQ_CHAIN})
    res = await orch.chat(_req(), **_repos(session))
    assert res.fallback_chain == ["backup"]
    assert fakes["groq"].called == []


async def test_groq_tokens_of_other_users_and_older_days_do_not_count(session, orch):
    spent = {GROQ_CHAIN[0]: 200_000}
    await _setup_groq(session, orch, spent, user_id=2)
    fakes = await _setup_groq(session, orch, spent, age_s=25 * 3600)
    await orch.chat(_req(), **_repos(session))
    assert fakes["groq"].called == [GROQ_CHAIN[0]]


async def test_explicit_spent_model_goes_to_the_next_provider(session, orch):
    fakes = await _setup_groq(session, orch, {GROQ_CHAIN[0]: 200_000})
    req = _req().model_copy(update={"model": GROQ_CHAIN[0]})
    res = await orch.chat(req, **_repos(session))
    assert res.provider == "backup"
    assert fakes["groq"].called == []


async def test_streaming_saturated_model_moves_to_next(session, orch):
    fakes = await _setup_groq(session, orch, {})
    fakes["groq"].errors[GROQ_CHAIN[0]] = _busy("groq")
    chunks = [c async for c in orch.stream(_req(), **_repos(session))]
    assert chunks
    assert fakes["groq"].called == GROQ_CHAIN[:2]
