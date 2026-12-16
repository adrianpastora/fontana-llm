"""Capability check used by routing (no DB needed)."""
from app.decisions.capabilities import supports
from app.decisions.schema import DecisionRequest


def _req(n=1, qtype="noul", assets=None):
    body = {
        "state": "x",
        "questions": {f"q{i}": {"type": qtype, "instructions": "?"} for i in range(n)},
    }
    if assets is not None:
        body["assets"] = assets
    return DecisionRequest.model_validate(body)


def test_supports_max_questions():
    req = _req(65)
    assert supports("cloudflare", "clef-flash", req) == (False, "at most 64 questions")
    assert supports("liquid", "d1.2", req) == (True, None)


def test_supports_at_limit():
    assert supports("cloudflare", "clef-flash", _req(64)) == (True, None)


def test_supports_assets():
    ok, why = supports("cloudflare", "clef-flash", _req(assets={"img": {"type": "image"}}))
    assert ok is False and why


def test_empty_assets_count_as_none():
    assert supports("cloudflare", "clef-flash", _req(assets={})) == (True, None)
    assert supports("cloudflare", "clef-flash", _req(assets=[])) == (True, None)


def test_unsupported_type():
    ok, why = supports("cloudflare", "clef-flash", _req(qtype="box"))
    assert ok is False and "box" in why


def test_no_limit_model():
    assert supports("perplexity", "pplx-decider-v1.3", _req(500)) == (True, None)


def test_unknown_model_or_chat_model():
    assert supports("cloudflare", "nope", _req(500)) == (True, None)
    assert supports("nope", "nope", _req(1)) == (True, None)
