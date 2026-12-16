"""Decision adapters: URL/body per provider, response parsing, validation.

No network: the httpx client is mocked, like test_embeddings_providers.py.
Fixtures in tests/fixtures/decisions; those marked ``_synthetic`` were written
from spec 5.8 + the TypeSafe format, not recorded from the live API.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.decisions.schema import DecisionRequest, validate_answers
from app.providers import DECISION_REGISTRY, PROVIDER_REGISTRY, build_decision_provider
from app.providers.base import ErrorKind, ProviderError

FIX = Path(__file__).parent / "fixtures"
NAMES = ["cloudflare", "liquid", "perplexity", "typesafe", "openrouter"]
MODELS = {
    "cloudflare": "clef-flash",
    "liquid": "d1.2",
    "perplexity": "pplx-decider-flash-v1.3",
    "typesafe": "jev-1.14",
    "openrouter": "typesafe/jev-1.14",
}
URLS = {
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts/0123456789abcdef0123456789abcdef/ai/run/@cf/cloudflare/clef-flash",
    "typesafe": "https://api.typesafe.ai/v1/systemone",
    "openrouter": "https://openrouter.ai/api/v1/systemone",
    "perplexity": "https://api.perplexity.ai/v1/decisions",
    "liquid": "https://api.liquid.ai/v1/systemone",
}


def _load(name: str) -> dict:
    return json.loads((FIX / "decisions" / name).read_text(encoding="utf-8"))


def _ex(name: str) -> dict:
    return json.loads((FIX / "typesafe" / "examples" / name).read_text(encoding="utf-8"))


def _request(**over) -> DecisionRequest:
    questions = {}
    for n in ("noul", "choice", "score"):
        questions.update(_ex(f"request-{n}.json")["questions"])
    body = {"model": "freeai", "state": "I was charged twice.", "questions": questions, **over}
    return DecisionRequest.model_validate(body)


EXPECTED = {}
for _n in ("noul", "choice", "score"):
    EXPECTED.update(_ex(f"response-{_n}.json")["answers"])


def _client(status: int, body: dict, headers: dict | None = None):
    resp = httpx.Response(status, content=json.dumps(body).encode(), headers=headers or {})
    post = AsyncMock(return_value=resp)
    client = MagicMock()
    client.post = post
    return client, post


def _provider(name: str):
    extra = {"account_id": "0123456789abcdef0123456789abcdef"} if name == "cloudflare" else {}
    return build_decision_provider(name, "key-1", MODELS[name], extra)


@pytest.mark.parametrize("name", NAMES)
async def test_ok_fixture_parses(name):
    body = _load(f"{name}_ok.json")
    client, _ = _client(200, body)
    result = await _provider(name).decide(_request(), MODELS[name], client)
    assert result.answers == EXPECTED
    assert result.usage_input_tokens > 0
    assert result.usage_estimated is False


@pytest.mark.parametrize("name", NAMES)
async def test_url_and_body_per_provider(name):
    client, post = _client(200, _load(f"{name}_ok.json"))
    req = _request(freeai={"profile": "p"}, assets={"img": {"type": "image", "url": "http://x/y.png"}})
    await _provider(name).decide(req, MODELS[name], client)
    args, kwargs = post.call_args
    assert args[0] == URLS[name]
    assert kwargs["headers"]["Authorization"] == "Bearer key-1"
    sent = kwargs["json"]
    assert "freeai" not in sent
    assert sent["state"] == "I was charged twice."
    assert set(sent["questions"]) == {"billing", "tone", "urgency"}
    if name == "liquid":
        assert sent["images"] == {"img": {"type": "image", "url": "http://x/y.png"}}
        assert "assets" not in sent
    else:
        assert "images" not in sent
    if name == "cloudflare":
        assert "model" not in sent  # the model is in the path
    else:
        assert sent["model"] == MODELS[name]


async def test_cloudflare_missing_account_id_no_network():
    client, post = _client(200, _load("cloudflare_ok.json"))
    p = build_decision_provider("cloudflare", "key-1", "clef-flash", {})
    with pytest.raises(ProviderError) as ei:
        await p.decide(_request(), "clef-flash", client)
    assert ei.value.kind == ErrorKind.AUTH
    assert "missing account_id" in ei.value.message
    post.assert_not_called()


@pytest.mark.parametrize("bad", ["acc123", "../../evil", "0123456789ABCDEF0123456789ABCDEF",
                                 "0123456789abcdef0123456789abcdef/x"])
async def test_cloudflare_invalid_account_id_no_network(bad):
    client, post = _client(200, _load("cloudflare_ok.json"))
    p = build_decision_provider("cloudflare", "key-1", "clef-flash", {"account_id": bad})
    with pytest.raises(ProviderError) as ei:
        await p.decide(_request(), "clef-flash", client)
    assert ei.value.kind == ErrorKind.AUTH
    assert "invalid account_id" in ei.value.message
    post.assert_not_called()


@pytest.mark.parametrize("name", NAMES)
async def test_missing_question_is_parsing(name):
    body = _load(f"{name}_ok.json")
    holder = body["result"] if name == "cloudflare" else body
    del holder["answers"]["billing"]
    client, _ = _client(200, body)
    with pytest.raises(ProviderError) as ei:
        await _provider(name).decide(_request(), MODELS[name], client)
    assert ei.value.kind == ErrorKind.PARSING


def _answers() -> dict:
    return copy.deepcopy(EXPECTED)


def test_unknown_choice_option_is_parsing():
    a = _answers()
    a["tone"]["probabilities"]["furious"] = 0.0
    with pytest.raises(ProviderError) as ei:
        validate_answers(_request(), a)
    assert ei.value.kind == ErrorKind.PARSING
    a = _answers()
    a["tone"]["choice"] = "furious"
    with pytest.raises(ProviderError):
        validate_answers(_request(), a)


def test_nan_is_parsing_and_tiny_overflow_clamped():
    a = _answers()
    a["billing"]["noul"] = 1.0000002
    assert validate_answers(_request(), a)["billing"]["noul"] == 1.0
    a["billing"]["noul"] = -0.0000002
    assert validate_answers(_request(), a)["billing"]["noul"] == 0.0
    for bad in (float("nan"), "NaN", None, 1.5, True):
        a = _answers()
        a["billing"]["noul"] = bad
        with pytest.raises(ProviderError) as ei:
            validate_answers(_request(), a)
        assert ei.value.kind == ErrorKind.PARSING


def test_probabilities_are_rescaled_to_one():
    a = _answers()
    a["tone"]["probabilities"] = {"angry": 0.3, "calm": 0.6, "excited": 0.3}
    out = validate_answers(_request(), a)
    probs = out["tone"]["probabilities"]
    assert sum(probs.values()) == pytest.approx(1.0)
    assert probs["calm"] == pytest.approx(0.5)
    assert a["tone"]["probabilities"]["calm"] == 0.6  # input untouched


def test_type_mismatch_and_unknown_type_passthrough():
    a = _answers()
    a["billing"] = {"type": "choice", "choice": "x", "probabilities": {"x": 1.0}, "confidence": 1}
    with pytest.raises(ProviderError):
        validate_answers(_request(), a)
    req = DecisionRequest.model_validate(
        {"state": "s", "questions": {"b": {"type": "box", "instructions": "where"}}}
    )
    raw = {"b": {"type": "box", "boxes": [1, 2]}}
    assert validate_answers(req, raw) == raw


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "status,kind",
    [(401, ErrorKind.AUTH), (429, ErrorKind.RATE_LIMITED), (529, ErrorKind.SERVER_ERROR),
     (400, ErrorKind.CLIENT_ERROR)],
)
async def test_status_mapping(name, status, kind):
    client, _ = _client(status, {"detail": "boom"}, {"Retry-After": "7"} if status == 429 else None)
    with pytest.raises(ProviderError) as ei:
        await _provider(name).decide(_request(), MODELS[name], client)
    assert ei.value.kind == kind
    assert ei.value.status == status
    if status == 429:
        assert ei.value.retry_after == 7


@pytest.mark.parametrize("name", NAMES)
async def test_error_fixtures_raise(name):
    fx = _load(f"{name}_error.json")
    client, _ = _client(fx["status"], fx["body"])
    with pytest.raises(ProviderError) as ei:
        await _provider(name).decide(_request(), MODELS[name], client)
    assert ei.value.kind == ErrorKind.CLIENT_ERROR


@pytest.mark.parametrize("name", NAMES)
async def test_usage_estimated_when_absent(name):
    body = _load(f"{name}_ok.json")
    holder = body["result"] if name == "cloudflare" else body
    holder.pop("usage")
    client, _ = _client(200, body)
    result = await _provider(name).decide(_request(), MODELS[name], client)
    assert result.usage_estimated is True
    assert result.usage_input_tokens > 0


async def test_network_error_is_network_kind():
    client = MagicMock()
    client.post = AsyncMock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(ProviderError) as ei:
        await _provider("typesafe").decide(_request(), "jev-1.14", client)
    assert ei.value.kind == ErrorKind.NETWORK


def test_decision_providers_not_in_chat_registry():
    for n in ("cloudflare", "liquid", "perplexity", "typesafe"):
        assert n not in PROVIDER_REGISTRY
    assert "openrouter" in PROVIDER_REGISTRY
    assert set(DECISION_REGISTRY) == set(NAMES)
    assert all(c.supports_decisions for c in DECISION_REGISTRY.values())
    assert build_decision_provider("groq", "k", None, None) is None
