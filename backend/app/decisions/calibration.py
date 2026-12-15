"""Pure-Python isotonic calibration, answer conversion and metrics (spec 5.5)."""
from __future__ import annotations

import math
from typing import Any, Optional, Sequence

from app.decisions.questions_repo import Sample
from app.decisions.settings_repo import DecisionSettings

Knots = list[tuple[float, float]]
_NOUL_KEY = "_"


def _clamp(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else float(v)


def _num(v: Any) -> Optional[float]:
    """Clamped float, or None for NaN / non-numeric values."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v):
        return None
    return _clamp(v)


def pav(xs: list[float], ys: list[float]) -> Knots:
    """Increasing isotonic regression (stack-of-blocks PAV). One knot per block:
    mean x and mean y of its samples; x ties are grouped first."""
    pairs = []
    for x, y in zip(xs, ys):
        cx, cy = _num(x), _num(y)
        if cx is not None and cy is not None:
            pairs.append((cx, cy))
    if not pairs:
        return []
    pairs.sort(key=lambda p: p[0])
    # block = [sum_x, sum_y, count, x_key]; samples sharing an x start in one block
    grouped: list[list[float]] = []
    for x, y in pairs:
        if grouped and grouped[-1][3] == x:
            grouped[-1][0] += x
            grouped[-1][1] += y
            grouped[-1][2] += 1
        else:
            grouped.append([x, y, 1, x])
    stack: list[list[float]] = []
    for b in grouped:
        stack.append(b)
        while len(stack) > 1 and stack[-2][1] / stack[-2][2] >= stack[-1][1] / stack[-1][2]:
            top = stack.pop()
            stack[-1][0] += top[0]
            stack[-1][1] += top[1]
            stack[-1][2] += top[2]
    return [(b[0] / b[2], b[1] / b[2]) for b in stack]


def apply_curve(knots: Sequence[Sequence[float]], x: float) -> float:
    """Piecewise-linear interpolation, flat outside the range, clamped to [0,1]."""
    if not knots:
        return _clamp(x)
    cx = _clamp(x)
    if len(knots) == 1 or cx <= knots[0][0]:
        return _clamp(knots[0][1])
    if cx >= knots[-1][0]:
        return _clamp(knots[-1][1])
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if cx <= x1:
            if x1 == x0:
                return _clamp(y1)
            return _clamp(y0 + (y1 - y0) * (cx - x0) / (x1 - x0))
    return _clamp(knots[-1][1])


def _probs(ans: Any) -> Optional[dict[str, float]]:
    p = ans.get("probabilities") if isinstance(ans, dict) else None
    if not isinstance(p, dict):
        return None
    out = {}
    for k, v in p.items():
        c = _num(v)
        if c is not None:
            out[str(k)] = c
    return out or None


def _argmax(probs: dict[str, float]) -> str:
    return max(sorted(probs), key=lambda k: probs[k])


def fit_question(qtype: str, samples: list[Sample]) -> dict:
    """Fit candidate-probability -> reference-probability curves."""
    if qtype == "noul":
        xs, ys = [], []
        for s in samples:
            c, r = _num(s.cand_answer.get("noul")), _num(s.ref_answer.get("noul"))
            if c is not None and r is not None:
                xs.append(c)
                ys.append(r)
        return {_NOUL_KEY: pav(xs, ys)}
    per_opt: dict[str, tuple[list[float], list[float]]] = {}
    for s in samples:
        cp, rp = _probs(s.cand_answer), _probs(s.ref_answer)
        if not cp or not rp:
            continue
        for opt in cp.keys() & rp.keys():
            xs, ys = per_opt.setdefault(opt, ([], []))
            xs.append(cp[opt])
            ys.append(rp[opt])
    return {opt: pav(xs, ys) for opt, (xs, ys) in sorted(per_opt.items())}


def _level_value(key: str, position: int) -> float:
    try:
        return float(int(key))
    except (TypeError, ValueError):
        return float(position)


def convert_answer(qtype: str, answer: dict, knots: dict, criteria: Any) -> dict:
    """Map a candidate answer onto the principal's scale (same format)."""
    out = dict(answer)
    if qtype == "noul":
        v = _num(answer.get("noul"))
        if v is None:
            return out
        out["noul"] = apply_curve(knots.get(_NOUL_KEY) or [], v)
        return out
    probs = _probs(answer)
    if not probs:
        return out
    conv = {o: apply_curve(knots[o], p) if knots.get(o) else p for o, p in probs.items()}
    total = sum(conv.values())
    conv = {o: v / total for o, v in conv.items()} if total > 0 else dict(probs)
    top = _argmax(conv)
    out["probabilities"] = conv
    out["confidence"] = conv[top]
    if qtype == "choice":
        out["choice"] = top
    else:
        order = sorted(conv, key=lambda k: _level_value(k, 0))
        out["score"] = sum(_level_value(k, i) * conv[k] for i, k in enumerate(order))
    return out


def _ranks(vals: list[float]) -> list[float]:
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(a: list[float], b: list[float]) -> float:
    """Spearman correlation with average ranks for ties; 0.0 if a series is constant."""
    n = min(len(a), len(b))
    if n < 2:
        return 0.0
    ra, rb = _ranks(list(a[:n])), _ranks(list(b[:n]))
    ma, mb = sum(ra) / n, sum(rb) / n
    va = sum((x - ma) ** 2 for x in ra)
    vb = sum((x - mb) ** 2 for x in rb)
    if va == 0 or vb == 0:
        return 0.0
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    return cov / math.sqrt(va * vb)


def _same_side(a: float, b: float, cut: float) -> bool:
    return (a >= cut) == (b >= cut)


def metrics(qtype: str, fit_samples: list[Sample], holdout_samples: list[Sample],
            knots: dict, cut_points: Optional[list[float]]) -> dict:
    """Agreement, MAE and Spearman over the holdout (spec 5.5)."""
    n = len(fit_samples) + len(holdout_samples)
    hits: list[bool] = []
    errs: list[float] = []
    raw_c: list[float] = []
    raw_r: list[float] = []
    cuts = [0.5] + [c for c in (cut_points or []) if c != 0.5]
    for s in holdout_samples:
        if qtype == "noul":
            c, r = _num(s.cand_answer.get("noul")), _num(s.ref_answer.get("noul"))
            if c is None or r is None:
                continue
            conv = apply_curve(knots.get(_NOUL_KEY) or [], c)
            hits.append(all(_same_side(conv, r, cut) for cut in cuts))
            errs.append(abs(conv - r))
            raw_c.append(c)
            raw_r.append(r)
        else:
            cp, rp = _probs(s.cand_answer), _probs(s.ref_answer)
            if not cp or not rp:
                continue
            ref_ans = s.ref_answer.get("choice") if qtype == "choice" else None
            win = ref_ans if ref_ans in rp else _argmax(rp)
            converted = convert_answer(qtype, s.cand_answer, knots, None)["probabilities"]
            hits.append(_argmax(converted) == win)
            errs.append(abs(converted.get(win, 0.0) - rp[win]))
            raw_c.append(cp.get(win, 0.0))
            raw_r.append(rp[win])
    if not hits:
        return {"n": n, "n_holdout": len(holdout_samples),
                "agreement": None, "mae": None, "rank_corr": None}
    return {"n": n, "n_holdout": len(holdout_samples),
            "agreement": sum(hits) / len(hits),
            "mae": sum(errs) / len(errs),
            "rank_corr": spearman(raw_c, raw_r)}


def meets_gates(m: dict, s: DecisionSettings) -> list[str]:
    """Reasons (Spanish) why an equivalence cannot be approved; empty if it can."""
    reasons: list[str] = []
    n = m.get("n") or 0
    if n < s.approve_min_n:
        reasons.append(f"faltan {s.approve_min_n - n} muestras ({n}/{s.approve_min_n})")
    if m.get("rank_corr") is None or m.get("agreement") is None:
        reasons.append("sin muestras de validación (holdout vacío)")
        return reasons
    if m["rank_corr"] < s.approve_min_rank_corr:
        reasons.append(f"correlación de rangos {m['rank_corr']:.2f} < {s.approve_min_rank_corr:.2f}")
    if m["agreement"] < s.approve_min_agreement:
        reasons.append(f"acuerdo {m['agreement']:.2f} < {s.approve_min_agreement:.2f}")
    return reasons
