"""Capability check: can this decision route serve this request?"""
from __future__ import annotations

from typing import Optional

from app.decisions.schema import DecisionRequest
from app.providers import catalog


def supports(provider: str, model_id: str, req: DecisionRequest) -> tuple[bool, Optional[str]]:
    """``(False, reason)`` when a question type is unsupported, there are more
    questions than the model allows, or assets are sent to a model without
    image support. Unknown models and models without a DecisionSpec pass."""
    spec = next(
        (m.decision for m in catalog.decision_models(provider) if m.id == model_id), None
    )
    if spec is None:
        return True, None
    for q in req.questions.values():
        if q.type not in spec.types:
            return False, f"unsupported question type: {q.type}"
    if spec.max_questions is not None and len(req.questions) > spec.max_questions:
        return False, f"at most {spec.max_questions} questions"
    if req.assets and not spec.images:
        return False, "the model does not accept images"
    return True, None
