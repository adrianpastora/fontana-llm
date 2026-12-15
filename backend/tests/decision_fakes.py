"""Scriptable fake decision providers for endpoint tests (no network)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

import pytest

from app.decisions.schema import DecisionRequest
from app.providers import DECISION_REGISTRY
from app.providers.base import BaseProvider, DecisionResult


@dataclass
class FakeCall:
    provider: str
    model: str
    req: DecisionRequest
    # What an adapter would put on the wire: the request without ``freeai``.
    body: dict = field(default_factory=dict)


def default_answers(req: DecisionRequest) -> dict[str, dict]:
    """A valid answer for every question (noul / choice / score)."""
    out: dict[str, dict] = {}
    for qid, q in req.questions.items():
        if q.type == "noul":
            out[qid] = {"type": "noul", "noul": 0.5}
        elif q.type == "choice":
            opts = list(q.criteria or {"a": ""})
            p = {o: 1.0 / len(opts) for o in opts}
            out[qid] = {"type": "choice", "choice": opts[0], "probabilities": p, "confidence": 0.5}
        elif q.type == "score":
            n = len(q.criteria or [0, 1])
            p = {str(i): 1.0 / n for i in range(n)}
            out[qid] = {"type": "score", "score": 0.0, "probabilities": p, "confidence": 0.5,
                        "legend": {str(i): str(c) for i, c in enumerate(q.criteria or [])}}
        else:
            out[qid] = {"type": q.type}
    return out


Behavior = Union[Exception, dict, Callable[[DecisionRequest], dict], None]


class FakeState:
    """Shared by every fake provider class: call log plus per-provider script.

    ``on(provider, behavior, model=None)``: an Exception is raised, a dict is
    returned as the answers, a callable gets the request, ``None`` restores
    the default (valid answers). ``model`` limits it to one route model id.
    """

    def __init__(self) -> None:
        self.calls: list[FakeCall] = []
        self.scripts: dict[tuple[str, Optional[str]], Behavior] = {}
        self.input_tokens = 100

    def on(self, provider: str, behavior: Behavior, model: Optional[str] = None) -> None:
        self.scripts[(provider, model)] = behavior

    def calls_to(self, provider: str) -> list[FakeCall]:
        return [c for c in self.calls if c.provider == provider]

    def behavior(self, provider: str, model: str) -> Behavior:
        if (provider, model) in self.scripts:
            return self.scripts[(provider, model)]
        return self.scripts.get((provider, None))


class FakeDecisionProvider(BaseProvider):
    supports_decisions = True
    state: FakeState
    name = "fake"

    async def decide(self, req: DecisionRequest, model: str, client: Any) -> DecisionResult:
        body = req.model_dump(exclude_none=True)
        body.pop("freeai", None)
        self.state.calls.append(FakeCall(self.name, model, req, body))
        b = self.state.behavior(self.name, model)
        if isinstance(b, Exception):
            raise b
        answers = b(req) if callable(b) else (b if isinstance(b, dict) else default_answers(req))
        return DecisionResult(
            model=model, answers=answers,
            usage_input_tokens=self.state.input_tokens, usage_output_tokens=0,
        )


def make_fake_classes(state: FakeState) -> dict[str, type[BaseProvider]]:
    return {
        name: type(f"Fake_{name}", (FakeDecisionProvider,), {"name": name, "state": state})
        for name in DECISION_REGISTRY
    }


@pytest.fixture
def fake_decision_registry(monkeypatch) -> FakeState:
    state = FakeState()
    for name, cls in make_fake_classes(state).items():
        monkeypatch.setitem(DECISION_REGISTRY, name, cls)
    return state
