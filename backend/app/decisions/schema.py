"""TypeSafe System One wire format plus the FreeAI control block.

The shapes mirror the saved OpenAPI
(``tests/fixtures/typesafe/openapi-2026-12-14.json``). Only ``noul``,
``choice`` and ``score`` are modelled; any other question/answer type
(e.g. ``box``) passes through untouched and marks the request as not
normalizable. Unknown fields are kept so they can be forwarded as-is.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, ValidationError

QuestionType = Literal["noul", "choice", "score"]
NORMALIZABLE_TYPES = ("noul", "choice", "score")


class Question(BaseModel):
    """``{type, instructions, criteria}``. ``criteria`` shape depends on type:
    noul -> ``{"true": ..., "false": ...}`` (optional), choice -> dict whose
    keys are the options, score -> list of 1..10 level descriptions.
    """
    model_config = ConfigDict(extra="allow")

    type: str
    instructions: Any = None
    criteria: Any = None


class FreeAIControls(BaseModel):
    model_config = ConfigDict(extra="forbid")

    normalize: bool = True
    fallback: Literal["approved", "none", "any"] = "approved"
    profile: Optional[str] = None


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: Optional[str] = None
    state: Union[str, dict, list]
    questions: dict[str, Question]
    # OpenAPI: {name: {type: "image", ...}}; a list is tolerated.
    assets: Union[dict[str, Any], list[Any], None] = None
    freeai: Optional[FreeAIControls] = None


class NoulAnswer(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["noul"]
    noul: float


class ChoiceAnswer(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    confidence: float


class ScoreAnswer(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["score"]
    score: float
    probabilities: dict[str, float]
    confidence: float
    legend: dict[str, Any]


def _answer_tag(v: Any) -> str:
    t = v.get("type") if isinstance(v, dict) else getattr(v, "type", None)
    return t if t in NORMALIZABLE_TYPES else "raw"


Answer = Annotated[
    Union[
        Annotated[NoulAnswer, Tag("noul")],
        Annotated[ChoiceAnswer, Tag("choice")],
        Annotated[ScoreAnswer, Tag("score")],
        Annotated[dict[str, Any], Tag("raw")],
    ],
    Discriminator(_answer_tag),
]


class Usage(BaseModel):
    model_config = ConfigDict(extra="allow")

    input_tokens: int
    output_tokens: int = 0


class DecisionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    answers: dict[str, Answer]
    usage: Usage
    freeai: Optional[dict] = None


def parse_controls(header: Optional[str], body_controls: Optional[dict]) -> FreeAIControls:
    """Merge the ``X-FreeAI-Decision`` header (JSON) with the body ``freeai``
    block; the body wins field by field. Raises ``ValueError`` (Spanish)."""
    merged: dict[str, Any] = {}
    if header:
        try:
            parsed = json.loads(header)
        except json.JSONDecodeError as exc:
            raise ValueError(f"La cabecera X-FreeAI-Decision no es JSON válido: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("La cabecera X-FreeAI-Decision debe ser un objeto JSON")
        merged.update(parsed)
    if body_controls:
        merged.update(body_controls)
    try:
        return FreeAIControls.model_validate(merged)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'controles'}: {e['msg']}" for e in exc.errors()
        )
        raise ValueError(f"Controles freeai no válidos ({detail})") from exc


def is_normalizable(req: DecisionRequest) -> bool:
    """True only for text-only requests made of noul/choice/score questions."""
    if req.assets:
        return False
    return all(q.type in NORMALIZABLE_TYPES for q in req.questions.values())
