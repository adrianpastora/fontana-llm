"""Question fingerprint: the key of calibration maps.

Identical question text gets the same fingerprint regardless of the request's
question id, whitespace runs, or the order of ``choice`` options.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.decisions.schema import Question

_WS = re.compile(r"\s+")


def _norm(value: Any) -> Any:
    """Collapse whitespace in every string (keys included), recursively.

    Dict keys that collapse to the same string keep the last one in original
    sorted-key order, so the result does not depend on insertion order.
    List order is preserved (score levels are positional).
    """
    if isinstance(value, str):
        return _WS.sub(" ", value).strip()
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k in sorted(value, key=str):
            out[_norm(str(k))] = _norm(value[k])
        return out
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    return value


def fingerprint(q: Question) -> str:
    obj = {
        "type": _norm(q.type),
        "instructions": _norm(q.instructions),
        "criteria": _norm(q.criteria),
    }
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "q_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def short(fp: str) -> str:
    """First 6 hex characters plus an ellipsis, for the panel."""
    return fp.removeprefix("q_")[:6] + "…"
