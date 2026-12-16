"""`/typesafe/v1/*` gateway: pass-through routing, quotas, budget, usage."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.db.models import UsageEventRow
from app.main import app
from app.providers.base import ErrorKind, ProviderError
from app.repositories import ClientRepository
from app.repositories.user_provider_repo import UserProviderRepository
from app.repositories.user_repo import UserRepository

from .decision_fakes import FakeState, fake_decision_registry  # noqa: F401

EX = Path(__file__).parent / "fixtures" / "typesafe" / "examples"


def _body(**over) -> dict:
    qs: dict = {}
    for n in ("noul", "choice", "score"):
        qs.update(json.loads((EX / f"request-{n}.json").read_text(encoding="utf-8"))["questions"])
    body = {"model": "jev-1.14", "state": "I was charged twice.", "questions": qs}
    body.update(over)
    return body


@pytest_asyncio.fixture
async def uid(seeded_session):
    return (await UserRepository(seeded_session).find_by_username("testadmin")).id


@pytest_asyncio.fixture
async def keys(seeded_session, uid):
    """Give the user keys for every decision provider."""
    repo = UserProviderRepository(seeded_session)
    for name in ("typesafe", "openrouter", "liquid", "perplexity"):
        await repo.upsert(uid, name, api_key=f"key-{name}")
    await repo.upsert(uid, "cloudflare", api_key="key-cf", extra={"account_id": "acc123"})
    await seeded_session.commit()


@pytest_asyncio.fixture
async def client(seeded_session, sessionmaker, uid):
    app.state.sessionmaker = sessionmaker
    from app.orchestrator import Orchestrator
    app.state.orchestrator = Orchestrator()
    _, raw = await ClientRepository(seeded_session).create("dec-app", user_id=uid, rpm_limit=600)
    await seeded_session.commit()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test",
        headers={"Authorization": f"Bearer {raw}"},
    ) as c:
        yield c
    await app.state.orchestrator.aclose()


def _err(kind: ErrorKind, provider="p", status=None, msg="boom") -> ProviderError:
    return ProviderError(provider, msg, kind=kind, status=status)


async def _events(sessionmaker):
    async with sessionmaker() as s:
        return (await s.execute(select(UsageEventRow).order_by(UsageEventRow.id))).scalars().all()


# ───────────── happy path ─────────────

@pytest.mark.asyncio
async def test_passthrough_ok_has_freeai_block_and_headers(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["freeai"]["provider"] == "typesafe"
    assert j["freeai"]["reference_model"] == "jev-1.14"
    assert j["freeai"]["normalized"] is False
    assert j["freeai"]["fallback_position"] == 0
    assert j["freeai"]["maps"] == {} and j["freeai"]["raw_answers"] is None
    assert j["model"] == "jev-1.14"
    assert j["usage"]["input_tokens"] == 100
    assert set(j["answers"]) == set(_body()["questions"])
    assert r.headers["X-FreeAI-Normalized"] == "false"
    assert r.headers["X-FreeAI-Provider"] == "typesafe"
    assert r.headers["X-FreeAI-Model"] == "jev-1.14"


@pytest.mark.asyncio
async def test_same_model_route_substitutes_without_map(client, keys, fake_decision_registry):
    fake_decision_registry.on("typesafe", _err(ErrorKind.RATE_LIMITED, "typesafe", 429))
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["freeai"]["provider"] == "openrouter"
    assert j["freeai"]["fallback_position"] == 1
    assert j["freeai"]["normalized"] is False
    assert j["model"] == "jev-1.14"          # provider prefix stripped
    assert fake_decision_registry.calls_to("openrouter")[0].model == "typesafe/jev-1.14"


@pytest.mark.asyncio
async def test_client_error_stops_chain(client, keys, fake_decision_registry):
    fake_decision_registry.on("typesafe", _err(ErrorKind.CLIENT_ERROR, "typesafe", 400, "bad body"))
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 400
    assert "bad body" in json.dumps(r.json()["detail"])
    assert fake_decision_registry.calls_to("openrouter") == []


@pytest.mark.asyncio
async def test_all_fail_503_with_attempts(client, keys, fake_decision_registry):
    fake_decision_registry.on("typesafe", _err(ErrorKind.SERVER_ERROR, "typesafe", 500))
    fake_decision_registry.on("openrouter", _err(ErrorKind.NETWORK, "openrouter"))
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["message"] == "ningún proveedor de decisión pudo contestar"
    assert len(d["attempts"]) == 2
    assert d["attempts"][0]["provider"] == "typesafe"
    assert d["attempts"][0]["error_kind"] == "server_error"


@pytest.mark.asyncio
async def test_partial_answer_tries_next(client, keys, fake_decision_registry):
    """Punto 1: a missing question id is PARSING; never return a partial answer."""
    def partial(req):
        from .decision_fakes import default_answers
        a = default_answers(req)
        a.pop(next(iter(a)))
        return a
    fake_decision_registry.on("typesafe", partial)
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "openrouter"
    assert set(r.json()["answers"]) == set(_body()["questions"])


# ───────────── controls ─────────────

@pytest.mark.asyncio
async def test_bad_control_header_400_no_provider_called(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(),
                          headers={"X-FreeAI-Decision": "{no json"})
    assert r.status_code == 400
    assert "X-FreeAI-Decision" in r.json()["detail"]
    assert fake_decision_registry.calls == []


@pytest.mark.asyncio
async def test_unknown_fallback_in_body_400(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(freeai={"fallback": "algo"}))
    assert r.status_code == 400
    assert isinstance(r.json()["detail"], str)
    assert fake_decision_registry.calls == []


@pytest.mark.asyncio
async def test_freeai_field_not_forwarded(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone",
                          json=_body(freeai={"profile": "producto-v2", "normalize": False}))
    assert r.status_code == 200, r.text
    c = fake_decision_registry.calls[0]
    assert "freeai" not in c.body
    assert c.req.freeai is None


@pytest.mark.asyncio
async def test_validation_error_422(client, keys, fake_decision_registry):
    body = _body()
    del body["state"]
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["body", "state"]
    assert fake_decision_registry.calls == []


# ───────────── model resolution ─────────────

@pytest.mark.asyncio
async def test_jev_latest_alias_maps_to_principal(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(model="jev-latest"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["reference_model"] == "jev-1.14"
    assert fake_decision_registry.calls[0].model == "jev-1.14"


@pytest.mark.asyncio
async def test_freeai_alias_uses_default_chain(client, keys, fake_decision_registry):
    # First catalog decision model with a keyed route is clef-flash (cloudflare).
    for m in ("freeai", "freeai-decide", None, ""):
        fake_decision_registry.calls.clear()
        r = await client.post("/typesafe/v1/systemone", json=_body(model=m))
        assert r.status_code == 200, r.text
        assert r.json()["freeai"]["provider"] == "cloudflare"


@pytest.mark.asyncio
async def test_unknown_model_400(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(model="nope-9"))
    assert r.status_code == 400
    assert fake_decision_registry.calls == []


@pytest.mark.asyncio
async def test_openrouter_prefix_pins_the_route(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(model="openrouter/typesafe/jev-1.14"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "openrouter"
    assert [c.provider for c in fake_decision_registry.calls] == ["openrouter"]


@pytest.mark.asyncio
async def test_route_id_with_canonical_goes_free_first(client, keys, fake_decision_registry):
    """Spec 5.8: "cloudflare/clef-flash" is also OpenRouter's (paid) route id, but
    the model has a free direct route, so it must not land on OpenRouter."""
    for model, provider in (("cloudflare/clef-flash", "cloudflare"), ("liquid/d1.2", "liquid")):
        fake_decision_registry.calls.clear()
        r = await client.post("/typesafe/v1/systemone", json=_body(model=model))
        assert r.status_code == 200, r.text
        assert r.json()["freeai"]["provider"] == provider
        assert [c.provider for c in fake_decision_registry.calls] == [provider]
    # A paid-only model named by its route id may use any keyed route, direct first.
    fake_decision_registry.calls.clear()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="typesafe/jev-1.14"))
    assert r.status_code == 200 and r.json()["freeai"]["provider"] == "typesafe"


@pytest.mark.asyncio
async def test_route_id_with_only_free_key_does_not_503(client, seeded_session, uid,
                                                         fake_decision_registry):
    await UserProviderRepository(seeded_session).upsert(
        uid, "cloudflare", api_key="k", extra={"account_id": "0" * 32})
    await seeded_session.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="cloudflare/clef-flash"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "cloudflare"


@pytest.mark.asyncio
async def test_capability_skip_records_attempt(client, keys, fake_decision_registry):
    qs = {f"q{i}": {"type": "noul", "instructions": f"q {i}"} for i in range(65)}
    r = await client.post("/typesafe/v1/systemone", json=_body(model="clef-flash", questions=qs))
    assert r.status_code == 503
    att = r.json()["detail"]["attempts"]
    assert att[0]["provider"] == "cloudflare" and "64" in att[0]["detail"]
    assert fake_decision_registry.calls == []


# ───────────── usage + budget ─────────────

@pytest.mark.asyncio
async def test_usage_event_strategy_and_budget(client, keys, fake_decision_registry, sessionmaker):
    r = await client.post("/typesafe/v1/systemone", json=_body(model="clef-flash"))
    assert r.status_code == 200, r.text
    ev = (await _events(sessionmaker))[-1]
    assert ev.strategy == "decision" and ev.outcome == "success"
    assert ev.provider_name == "cloudflare" and ev.model == "clef-flash"
    assert ev.budget_units and ev.budget_units > 0
    assert ev.cost_usd == 0
    assert ev.prompt_tokens == 100
    # real units for 100 tokens at 3455/M, rounded up
    assert ev.budget_units == 1
    async with sessionmaker() as s:
        used = (await s.execute(text("SELECT units FROM provider_budget_usage"))).scalar_one()
    assert used == ev.budget_units


@pytest.mark.asyncio
async def test_paid_route_cost_from_prices(client, keys, fake_decision_registry, sessionmaker, seeded_session):
    from app.repositories import PricingRepository
    from app.repositories.pricing_repo import ModelPriceDTO
    await PricingRepository(seeded_session).upsert(ModelPriceDTO("typesafe", "jev-1.14", 0.042, 0.0))
    await seeded_session.commit()
    fake_decision_registry.input_tokens = 1_000_000
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    ev = (await _events(sessionmaker))[-1]
    assert ev.provider_name == "typesafe" and ev.budget_units is None
    assert ev.cost_usd == pytest.approx(0.042)


@pytest.mark.asyncio
async def test_budget_exhausted_skips_provider(client, keys, fake_decision_registry, sessionmaker, uid):
    async with sessionmaker() as s:
        await s.execute(text(
            "INSERT INTO provider_budget_usage (user_id, provider_name, day_utc, units) "
            "VALUES (:u, 'cloudflare', (NOW() AT TIME ZONE 'UTC')::date, 10000)"), {"u": uid})
        await s.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="clef-flash"))
    assert r.status_code == 503
    att = r.json()["detail"]["attempts"]
    assert att[0]["provider"] == "cloudflare" and att[0]["detail"] == "presupuesto diario agotado"
    assert fake_decision_registry.calls == []


@pytest.mark.asyncio
async def test_failure_refunds_budget(client, keys, fake_decision_registry, sessionmaker):
    fake_decision_registry.on("cloudflare", _err(ErrorKind.SERVER_ERROR, "cloudflare", 500))
    r = await client.post("/typesafe/v1/systemone", json=_body(model="clef-flash"))
    assert r.status_code == 503
    async with sessionmaker() as s:
        used = (await s.execute(text("SELECT units FROM provider_budget_usage"))).scalar_one()
    assert used == 0
    ev = (await _events(sessionmaker))[-1]
    assert ev.strategy == "decision" and ev.outcome == "server_error"


@pytest.mark.asyncio
async def test_decision_rate_kind_isolated_from_chat(client, keys, fake_decision_registry, sessionmaker):
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200
    async with sessionmaker() as s:
        kinds = (await s.execute(text("SELECT DISTINCT kind FROM rate_events"))).scalars().all()
    assert kinds == ["decision"]


# ───────────── auth, models ─────────────

@pytest.mark.asyncio
async def test_paid_only_key_not_used_unprompted(client, seeded_session, uid, fake_decision_registry):
    """Only an OpenRouter key: clef-flash (free route = Cloudflare) must not use the paid route."""
    await UserProviderRepository(seeded_session).upsert(uid, "openrouter", api_key="k")
    await seeded_session.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="clef-flash"))
    assert r.status_code == 503
    assert r.json()["detail"]["attempts"] == []
    assert fake_decision_registry.calls == []
    r = await client.post("/typesafe/v1/systemone", json=_body(model="d1.2"))
    assert r.status_code == 503 and fake_decision_registry.calls == []
    # The automatic default never lands on a paid model (spec 5.8).
    for m in ("freeai", "freeai-decide", None, ""):
        r = await client.post("/typesafe/v1/systemone", json=_body(model=m))
        assert r.status_code == 503 and r.json()["detail"]["attempts"] == []
    assert fake_decision_registry.calls == []
    # An explicit pick of a paid-only model is served, and /models lists it.
    r = await client.post("/typesafe/v1/systemone", json=_body(model="jev-1.14"))
    assert r.status_code == 200 and r.json()["freeai"]["provider"] == "openrouter"
    r = await client.post("/typesafe/v1/systemone", json=_body(model="jev-latest"))
    assert r.status_code == 200 and r.json()["freeai"]["provider"] == "openrouter"
    fake_decision_registry.calls.clear()
    names = [m["name"] for m in (await client.get("/typesafe/v1/models")).json()["models"]]
    assert "clef-flash" not in names and "d1.2" not in names
    assert "jev-1.14" in names
    # an OpenRouter route id of a model with a free route still goes free-first
    r = await client.post("/typesafe/v1/systemone", json=_body(model="cloudflare/clef-flash"))
    assert r.status_code == 503 and r.json()["detail"]["attempts"] == []
    # "openrouter/<route id>" names the paid route: allowed
    r = await client.post("/typesafe/v1/systemone",
                          json=_body(model="openrouter/cloudflare/clef-flash"))
    assert r.status_code == 200 and r.json()["freeai"]["provider"] == "openrouter"


@pytest.mark.asyncio
async def test_requires_client_key(client, keys, fake_decision_registry):
    r = await client.post("/typesafe/v1/systemone", json=_body(), headers={"Authorization": "Bearer bad"})
    assert r.status_code == 401
    r = await client.get("/typesafe/v1/models", headers={"Authorization": "Bearer bad"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_models_lists_user_routes(client, keys, fake_decision_registry, seeded_session, uid):
    r = await client.get("/typesafe/v1/models")
    assert r.status_code == 200
    names = [m["name"] for m in r.json()["models"]]
    assert "jev-1.14" in names and "clef-flash" in names and "d1.2" in names
    assert "freeai" in names and "freeai-decide" in names
    for m in r.json()["models"]:
        assert set(m) == {"name", "description", "release_date"}


@pytest.mark.asyncio
async def test_models_only_user_routes(client, seeded_session, uid, fake_decision_registry):
    await UserProviderRepository(seeded_session).upsert(uid, "liquid", api_key="k")
    await seeded_session.commit()
    names = [m["name"] for m in (await client.get("/typesafe/v1/models")).json()["models"]]
    assert "d1.2" in names and "jev-1.14" not in names and "clef-flash" not in names


# ───────────── pure resolution ─────────────

def test_resolve_principal_pure():
    from app.decisions.router_core import ChainEntry, UnknownModel, resolve_principal
    chain = [ChainEntry("clef-flash"), ChainEntry("jev-1.14")]
    assert resolve_principal(None, chain) is chain[0]
    assert resolve_principal("freeai-decide", chain) is chain[0]
    assert resolve_principal("jev-latest", chain) is chain[1]
    assert resolve_principal("jev-latest", chain[:1]) == ChainEntry("jev-1.14")
    assert resolve_principal("typesafe/jev-1.14", chain) == ChainEntry("jev-1.14")
    assert resolve_principal("cloudflare/clef-flash", chain) == ChainEntry("clef-flash")
    assert resolve_principal("inception/mercury-decide", chain) == ChainEntry("mercury-decide")
    assert resolve_principal("openrouter/typesafe/jev-1.14", chain) == ChainEntry("jev-1.14", ["openrouter"])
    assert resolve_principal("openrouter/cloudflare/clef-flash", chain) == ChainEntry(
        "clef-flash", ["openrouter"])
    assert resolve_principal("cloudflare/clef", chain) == ChainEntry("clef", ["cloudflare"])
    assert resolve_principal("clef-flash", chain) == ChainEntry("clef-flash")
    with pytest.raises(UnknownModel):
        resolve_principal("zzz", chain)



# ───────────── approved fallbacks and conversion (task 14) ─────────────

REF, CAND = "jev-1.14", "d1.2"
CURVE = {"_": [[0.0, 0.0], [0.55, 0.40], [1.0, 1.0]]}


def _fp_of(body: dict, qid: str) -> str:
    from app.decisions.fingerprint import fingerprint
    from app.decisions.schema import Question
    return fingerprint(Question.model_validate(body["questions"][qid]))


async def _chain(session, uid, fallback=CAND):
    from app.decisions.router_core import ChainEntry
    from app.decisions.settings_repo import SettingsRepository
    await SettingsRepository(session).put(
        uid, chain=[ChainEntry(REF), ChainEntry(fallback)])
    await session.commit()


async def _approve(session, uid, body, qids=None, state="approved"):
    from app.decisions.maps_repo import MapsRepository
    repo = MapsRepository(session)
    for qid in qids or body["questions"]:
        fp = _fp_of(body, qid)
        mv = await repo.create(uid, fp, REF, CAND, CURVE, {"n": 300}, 300)
        await repo._set(uid, fp, REF, CAND, state, mv.version, None, "test")
    await session.commit()


def _principal_down(reg):
    for name in ("typesafe", "openrouter"):  # both routes of the principal
        reg.on(name, _err(ErrorKind.RATE_LIMITED, name, 429))


def _cand_answers(req):
    from .decision_fakes import default_answers
    a = default_answers(req)
    if "billing" in a:
        a["billing"] = {"type": "noul", "noul": 0.55}
    return a


@pytest.mark.asyncio
async def test_unapproved_candidate_never_answers(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_approved_for_2_of_3_questions_not_used(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body, ["billing", "tone"])
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_approved_candidate_converted(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    fake_decision_registry.on("liquid", _cand_answers)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["freeai"]["provider"] == "liquid" and j["freeai"]["normalized"] is True
    assert j["freeai"]["fallback_position"] == 2  # after typesafe and openrouter
    assert j["answers"]["billing"]["noul"] == pytest.approx(0.40)
    assert j["freeai"]["raw_answers"]["billing"]["noul"] == pytest.approx(0.55)
    assert j["freeai"]["maps"]["billing"] == {"version": 1, "fingerprint": _fp_of(body, "billing")}
    assert set(j["freeai"]["maps"]) == set(body["questions"])
    assert r.headers["X-FreeAI-Normalized"] == "true"
    assert "unapproved" not in j["freeai"]


@pytest.mark.asyncio
async def test_normalize_false_returns_raw_of_approved(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body(freeai={"normalize": False})
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    fake_decision_registry.on("liquid", _cand_answers)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["freeai"]["provider"] == "liquid" and j["freeai"]["normalized"] is False
    assert j["answers"]["billing"]["noul"] == pytest.approx(0.55)
    assert r.headers["X-FreeAI-Normalized"] == "false"


@pytest.mark.asyncio
async def test_fallback_none_skips_candidates(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body(freeai={"fallback": "none"})
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_fallback_any_marks_unapproved(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    _principal_down(fake_decision_registry)
    fake_decision_registry.on("liquid", _cand_answers)
    r = await client.post("/typesafe/v1/systemone", json=_body(freeai={"fallback": "any"}))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["freeai"]["unapproved"] is True and j["freeai"]["normalized"] is False
    assert j["answers"]["billing"]["noul"] == pytest.approx(0.55)
    assert r.headers["X-FreeAI-Normalized"] == "false"


@pytest.mark.asyncio
async def test_assets_only_principal(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body(assets={"img": {"type": "image", "url": "https://x/y.png"}})
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_changed_question_text_not_converted(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body)
    body["questions"]["billing"]["instructions"] = "Is this about an invoice?"
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_suspended_approval_not_used(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body, state="suspended")
    _principal_down(fake_decision_registry)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert fake_decision_registry.calls_to("liquid") == []


@pytest.mark.asyncio
async def test_candidate_missing_qid_fails_route(client, keys, fake_decision_registry, seeded_session, uid):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)

    def partial(req):
        a = _cand_answers(req)
        a.pop("tone")
        return a
    fake_decision_registry.on("liquid", partial)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    assert [a["provider"] for a in r.json()["detail"]["attempts"]] == ["typesafe", "openrouter", "liquid"]


# ───────────── lazy, batched map lookups (task 14 fix) ─────────────

def _spy_active_maps(monkeypatch):
    from app.decisions.maps_repo import MapsRepository
    calls: list = []
    orig = MapsRepository.active_maps

    async def spy(self, user_id, fps, ref, cand):
        calls.append((list(fps), ref, cand))
        return await orig(self, user_id, fps, ref, cand)
    monkeypatch.setattr(MapsRepository, "active_maps", spy)
    return calls


@pytest.mark.asyncio
async def test_principal_answer_does_no_map_lookup(
        client, keys, fake_decision_registry, seeded_session, uid, monkeypatch):
    await _chain(seeded_session, uid)
    await _approve(seeded_session, uid, _body())
    calls = _spy_active_maps(monkeypatch)
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200 and r.json()["freeai"]["provider"] == "typesafe"
    assert calls == []


@pytest.mark.asyncio
async def test_backup_lookup_is_one_batched_query(
        client, keys, fake_decision_registry, seeded_session, uid, monkeypatch):
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    fake_decision_registry.on("liquid", _cand_answers)
    calls = _spy_active_maps(monkeypatch)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 200 and r.json()["freeai"]["fallback_position"] == 2
    assert len(calls) == 1
    assert sorted(calls[0][0]) == sorted(_fp_of(body, q) for q in body["questions"])
    assert calls[0][1:] == (REF, CAND)


@pytest.mark.asyncio
async def test_shadow_strategy_never_uses_backups(
        keys, fake_decision_registry, seeded_session, uid, monkeypatch):
    import httpx
    from app.decisions.router_core import AllCandidatesFailed, ChainEntry, decide
    from app.decisions.schema import DecisionRequest, FreeAIControls
    await _chain(seeded_session, uid)
    body = _body()
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    calls = _spy_active_maps(monkeypatch)
    async with httpx.AsyncClient() as http:
        with pytest.raises(AllCandidatesFailed):
            await decide(seeded_session, uid, DecisionRequest.model_validate(body),
                         FreeAIControls(), client=http, strategy="decision_shadow",
                         principal=ChainEntry(REF))
    assert fake_decision_registry.calls_to("liquid") == [] and calls == []


@pytest.mark.asyncio
async def test_conversion_failure_skips_remaining_routes_of_backup(
        client, keys, fake_decision_registry, seeded_session, uid, monkeypatch):
    from app.decisions import router_core
    from app.decisions.router_core import ChainEntry
    from app.decisions.settings_repo import SettingsRepository
    await SettingsRepository(seeded_session).put(
        uid, chain=[ChainEntry(REF), ChainEntry(CAND, ["liquid", "openrouter"])])
    await seeded_session.commit()
    body = _body()
    await _approve(seeded_session, uid, body)
    _principal_down(fake_decision_registry)
    fake_decision_registry.on("liquid", _cand_answers)

    def boom(*a, **k):
        raise ValueError("boom")
    monkeypatch.setattr(router_core.calibration, "convert_answer", boom)
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 503
    att = r.json()["detail"]["attempts"]
    assert [a["provider"] for a in att] == ["typesafe", "openrouter", "liquid", "openrouter"]
    assert att[2]["error_kind"] == "parsing" and "conversión" in att[2]["detail"]
    assert att[3]["error_kind"] == "parsing"
    assert len(fake_decision_registry.calls_to("liquid")) == 1
    # the backup's openrouter route (liquid/d1.2) was never called
    assert [c.model for c in fake_decision_registry.calls_to("openrouter")] == ["typesafe/jev-1.14"]


@pytest.mark.asyncio
async def test_malformed_stored_chain_is_422(client, keys, seeded_session, uid,
                                             fake_decision_registry):
    await seeded_session.execute(text(
        "INSERT INTO decision_settings (user_id, chain) VALUES (:u, CAST(:c AS jsonb))"),
        {"u": uid, "c": '[{"model": 5}]'})
    await seeded_session.commit()
    body = _body()
    body.pop("model")
    r = await client.post("/typesafe/v1/systemone", json=body)
    assert r.status_code == 422, r.text
    assert "mal formada" in r.json()["detail"]
