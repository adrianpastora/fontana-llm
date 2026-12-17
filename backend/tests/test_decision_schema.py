"""TypeSafe wire format: schema models and Fontana controls (no DB needed)."""
import json
from pathlib import Path

import pytest

from app.decisions.schema import (
    DecisionRequest,
    DecisionResponse,
    FreeAIControls,
    is_normalizable,
    parse_controls,
)

EXAMPLES = Path(__file__).parent / "fixtures" / "typesafe" / "examples"


def _load(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("response-*.json")), ids=lambda p: p.stem)
def test_examples_roundtrip(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert DecisionResponse.model_validate(raw).model_dump(exclude_unset=True) == raw


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("request-*.json")), ids=lambda p: p.stem)
def test_request_examples_roundtrip(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    dumped = DecisionRequest.model_validate(raw).model_dump(exclude_unset=True)
    assert dumped == raw


def test_response_freeai_block_is_optional_and_kept():
    raw = _load("response-noul.json")
    raw["freeai"] = {"provider": "cloudflare", "normalized": True}
    assert DecisionResponse.model_validate(raw).model_dump()["freeai"] == raw["freeai"]


def test_request_keeps_unknown_fields():
    raw = _load("request-noul.json")
    raw["x_extra"] = 1
    assert DecisionRequest.model_validate(raw).model_dump()["x_extra"] == 1


def test_controls_body_overrides_header():
    c = parse_controls('{"fallback":"none","profile":"a"}', {"fallback": "any"})
    assert (c.fallback, c.profile, c.normalize) == ("any", "a", True)


def test_controls_defaults():
    c = parse_controls(None, None)
    assert c == FreeAIControls(normalize=True, fallback="approved", profile=None)


def test_controls_bad_json_header_raises():
    with pytest.raises(ValueError):
        parse_controls("{no", None)


def test_controls_header_not_object_raises():
    with pytest.raises(ValueError):
        parse_controls("[1]", None)


def test_controls_unknown_fallback_raises():
    with pytest.raises(ValueError):
        parse_controls(None, {"fallback": "algo"})


def test_controls_unknown_key_raises():
    with pytest.raises(ValueError):
        parse_controls(None, {"nrmalize": False})


def test_controls_error_message_is_spanish():
    with pytest.raises(ValueError, match="Invalid freeai controls"):
        parse_controls(None, {"fallback": "algo"})


def test_is_normalizable():
    raw = {
        "model": "jev-latest",
        "state": "x",
        "questions": {
            "a": {"type": "noul", "instructions": "?"},
            "b": {"type": "choice", "instructions": "?", "criteria": {"x": "y"}},
            "c": {"type": "score", "instructions": "?", "criteria": ["lo", "hi"]},
        },
    }
    assert is_normalizable(DecisionRequest.model_validate(raw)) is True
    assert is_normalizable(DecisionRequest.model_validate({**raw, "assets": [{"type": "image"}]})) is False
    raw["questions"]["d"] = {"type": "box", "instructions": "find it"}
    assert is_normalizable(DecisionRequest.model_validate(raw)) is False
