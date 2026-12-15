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


# ─── provider answer validation ───
_EPS = 1e-6


def validate_answers(req: DecisionRequest, answers: dict) -> dict:
    """Check a provider's answers against the request and clean them up.

    Raises ``ProviderError(kind=PARSING)`` when a question has no answer, the
    type differs, a ``choice`` mentions an option that does not exist, a value
    is NaN / not a number, or a value is outside [0, 1] by more than 1e-6.
    Values within the tolerance are clipped, and the ``probabilities`` of
    ``choice`` and ``score`` are rescaled to sum 1. Unknown question types
    (e.g. ``box``) pass through untouched. Returns new dicts; the input is
    not modified. Only the requested question ids are returned.
    """
    # Lazy: providers/__init__ imports the adapters, which import this module.
    from ..providers.base import ErrorKind, ProviderError

    def bad(msg: str):
        return ProviderError("decision", msg, kind=ErrorKind.PARSING)

    def num(qid: str, field: str, v: Any, lo: float = 0.0, hi: float = 1.0) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (
            float("inf"), float("-inf")
        ):
            raise bad(f"'{qid}': {field} no es un número válido")
        if v < lo - _EPS or v > hi + _EPS:
            raise bad(f"'{qid}': {field} fuera de rango")
        return min(max(float(v), lo), hi)

    def probs(qid: str, raw: Any, allowed: Optional[list[str]]) -> dict[str, float]:
        if not isinstance(raw, dict) or not raw:
            raise bad(f"'{qid}': faltan las probabilidades")
        if allowed is not None:
            extra = [k for k in raw if k not in allowed]
            if extra:
                raise bad(f"'{qid}': opción desconocida {extra[0]!r}")
        clean = {str(k): num(qid, f"probabilidad {k}", v) for k, v in raw.items()}
        if allowed is not None:
            clean = {k: clean.get(k, 0.0) for k in allowed}
        total = sum(clean.values())
        if total <= 0:
            raise bad(f"'{qid}': las probabilidades suman 0")
        return {k: v / total for k, v in clean.items()}

    out: dict[str, Any] = {}
    for qid, q in req.questions.items():
        if not isinstance(answers, dict) or qid not in answers:
            raise bad(f"falta la respuesta de '{qid}'")
        a = answers[qid]
        if q.type not in NORMALIZABLE_TYPES:
            out[qid] = a
            continue
        if not isinstance(a, dict) or a.get("type") != q.type:
            raise bad(f"'{qid}': el tipo no coincide (esperado {q.type})")
        a = dict(a)
        if q.type == "noul":
            a["noul"] = num(qid, "noul", a.get("noul"))
        elif q.type == "choice":
            options = list(q.criteria) if isinstance(q.criteria, dict) and q.criteria else None
            a["probabilities"] = probs(qid, a.get("probabilities"), options)
            if a.get("choice") not in a["probabilities"]:
                raise bad(f"'{qid}': opción desconocida {a.get('choice')!r}")
            a["confidence"] = num(qid, "confidence", a.get("confidence"))
        else:  # score
            levels = None
            if isinstance(q.criteria, list) and q.criteria:
                levels = [str(i) for i in range(len(q.criteria))]
            a["probabilities"] = probs(qid, a.get("probabilities"), levels)
            top = float(len(q.criteria) - 1) if levels else 9.0
            a["score"] = num(qid, "score", a.get("score"), 0.0, max(top, 9.0))
            a["confidence"] = num(qid, "confidence", a.get("confidence"))
        out[qid] = a
    return out
