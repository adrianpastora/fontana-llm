import datetime as dt
import math

import pytest

from app.decisions.calibration import (
    apply_curve, convert_answer, fit_question, meets_gates, metrics, pav, spearman,
)
from app.decisions.questions_repo import Sample
from app.decisions.settings_repo import DecisionSettings

NOW = dt.datetime(2026, 12, 14)


def S(ref, cand, i=0, holdout=False):
    return Sample(i, ref, cand, "shadow", holdout, NOW)


def noul(p):
    return {"type": "noul", "noul": p}


def choice(probs):
    best = max(probs, key=probs.get)
    return {"type": "choice", "choice": best, "confidence": probs[best], "probabilities": probs}


def test_pav_already_monotone():
    assert pav([0, .5, 1], [0, .5, 1]) == [(0, 0), (.5, .5), (1, 1)]


def test_pav_pools_violation():
    assert pav([0, 1, 2], [1, 0, 2]) == [(0.5, 0.5), (2, 2)]


def test_pav_pools_violation_unit_range():
    assert pav([0, .5, 1], [.8, .2, 1]) == [(0.25, 0.5), (1, 1)]


def test_pav_constant():
    out = pav([.1, .2, .3], [.4, .4, .4])
    assert len(out) == 1 and out[0][1] == pytest.approx(.4)


def test_pav_ties_in_x():
    out = pav([.5, .5, .5, 1.0], [0.2, 0.4, 0.6, 0.9])
    assert out == [(pytest.approx(.5), pytest.approx(.4)), (1.0, pytest.approx(.9))]


def test_pav_empty():
    assert pav([], []) == []


def test_apply_interpolates_and_clamps():
    k = [(0.2, 0.1), (0.8, 0.9)]
    assert apply_curve(k, 0.5) == pytest.approx(0.5)
    assert apply_curve(k, 0.0) == pytest.approx(0.1)
    assert apply_curve(k, 1.0) == pytest.approx(0.9)
    assert apply_curve([(0.3, 0.4)], 0.9) == pytest.approx(0.4)


def test_apply_never_outside_unit():
    assert apply_curve([(0.0, 0.5), (1.0, 1.2)], 1.0) == 1.0
    assert apply_curve([(0.0, -0.2), (1.0, 0.5)], 0.0) == 0.0


def test_fit_noul_and_convert():
    samples = [S(noul(r), noul(c), i) for i, (c, r) in enumerate(
        [(0.1, 0.0), (0.3, 0.2), (0.5, 0.4), (0.7, 0.8), (0.9, 1.0)])]
    knots = fit_question("noul", samples)
    assert list(knots) == ["_"]
    out = convert_answer("noul", noul(0.5), knots, None)
    assert out["type"] == "noul" and out["noul"] == pytest.approx(0.4)


def test_choice_renormalized_and_argmax():
    ref = [choice({"a": 0.2, "b": 0.8}), choice({"a": 0.9, "b": 0.1}), choice({"a": 0.5, "b": 0.5})]
    cand = [choice({"a": 0.1, "b": 0.9}), choice({"a": 0.8, "b": 0.2}), choice({"a": 0.5, "b": 0.5})]
    knots = fit_question("choice", [S(r, c, i) for i, (r, c) in enumerate(zip(ref, cand))])
    assert set(knots) == {"a", "b"}
    out = convert_answer("choice", choice({"a": 0.8, "b": 0.2}), knots, None)
    probs = out["probabilities"]
    assert sum(probs.values()) == pytest.approx(1.0)
    assert out["choice"] == max(probs, key=probs.get)
    assert out["confidence"] == pytest.approx(probs[out["choice"]])


def test_choice_all_zero_keeps_original():
    knots = {"a": [(0.0, 0.0), (1.0, 0.0)], "b": [(0.0, 0.0), (1.0, 0.0)]}
    orig = choice({"a": 0.7, "b": 0.3})
    out = convert_answer("choice", orig, knots, None)
    assert out["probabilities"] == {"a": 0.7, "b": 0.3}
    assert out["choice"] == "a"


def test_choice_option_without_curve_keeps_probability():
    knots = {"a": [(0.0, 0.0), (1.0, 0.5)]}
    out = convert_answer("choice", choice({"a": 0.6, "b": 0.4}), knots, None)
    assert out["probabilities"]["a"] == pytest.approx(0.3 / 0.7)
    assert out["probabilities"]["b"] == pytest.approx(0.4 / 0.7)


def test_score_expected_value_and_legend_kept():
    legend = {"0": "low", "1": "mid", "2": "high"}
    ans = {"type": "score", "score": 1.7, "confidence": 0.8, "legend": legend,
           "probabilities": {"0": 0.1, "1": 0.1, "2": 0.8}}
    ident = {k: [(0.0, 0.0), (1.0, 1.0)] for k in "012"}
    out = convert_answer("score", ans, ident, ["x", "y", "z"])
    assert out["score"] == pytest.approx(0.1 * 1 + 0.8 * 2)
    assert out["confidence"] == pytest.approx(0.8)
    assert out["legend"] == legend


def test_order_preserved():
    knots = fit_question("choice", [
        S(choice({"a": 0.1, "b": 0.9}), choice({"a": 0.2, "b": 0.6}), 0),
        S(choice({"a": 0.9, "b": 0.1}), choice({"a": 0.7, "b": 0.3}), 1),
        S(choice({"a": 0.5, "b": 0.5}), choice({"a": 0.4, "b": 0.5}), 2),
    ])
    xs = [i / 20 for i in range(21)]
    for k in knots.values():
        ys = [apply_curve(k, x) for x in xs]
        assert ys == sorted(ys)
    for pa, pb in [(0.7, 0.3), (0.6, 0.5)]:
        assert apply_curve(knots["a"], pa) >= apply_curve(knots["a"], pb)


def test_spearman_known():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert spearman([1, 1, 1], [1, 2, 3]) == 0.0
    assert spearman([1, 2, 2, 3], [1, 2, 2, 3]) == pytest.approx(1.0)


def test_agreement_uses_cut_points():
    knots = {"_": [(0.0, 0.0), (1.0, 1.0)]}
    h = [S(noul(0.45), noul(0.38), 0, True)]
    assert metrics("noul", [], h, knots, None)["agreement"] == 1.0
    assert metrics("noul", [], h, knots, [0.4])["agreement"] == 0.0


def test_metrics_noul_values():
    knots = {"_": [(0.0, 0.0), (1.0, 1.0)]}
    h = [S(noul(0.9), noul(0.8), 0, True), S(noul(0.1), noul(0.2), 1, True),
         S(noul(0.7), noul(0.3), 2, True)]
    m = metrics("noul", [S(noul(.5), noul(.5), 9)], h, knots, None)
    assert m["n"] == 4 and m["n_holdout"] == 3
    assert m["agreement"] == pytest.approx(2 / 3)
    assert m["mae"] == pytest.approx((0.1 + 0.1 + 0.4) / 3)
    assert m["rank_corr"] == pytest.approx(1.0)


def test_metrics_choice_uses_reference_winner():
    ident = {k: [(0.0, 0.0), (1.0, 1.0)] for k in "ab"}
    h = [S(choice({"a": 0.8, "b": 0.2}), choice({"a": 0.7, "b": 0.3}), 0, True),
         S(choice({"a": 0.3, "b": 0.7}), choice({"a": 0.6, "b": 0.4}), 1, True)]
    m = metrics("choice", [], h, ident, None)
    assert m["agreement"] == pytest.approx(0.5)
    # winner a for first (cand .7 vs ref .8), winner b for second (cand .4 vs ref .7)
    assert m["mae"] == pytest.approx((0.1 + 0.3) / 2)


def test_metrics_empty_holdout():
    m = metrics("noul", [S(noul(.5), noul(.5))], [], {"_": [(0, 0)]}, None)
    assert m["agreement"] is None and m["mae"] is None and m["rank_corr"] is None
    assert m["n"] == 1 and m["n_holdout"] == 0
    reasons = meets_gates(m, DecisionSettings())
    assert any("holdout" in r for r in reasons)


def test_gates_messages():
    s = DecisionSettings()
    m = {"n": 162, "n_holdout": 30, "agreement": 0.9, "mae": 0.1, "rank_corr": 0.9}
    assert meets_gates(m, s) == ["38 more samples needed (162/200)"]
    ok = dict(m, n=200)
    assert meets_gates(ok, s) == []
    bad = dict(ok, rank_corr=0.72, agreement=0.81)
    assert meets_gates(bad, s) == ["rank correlation 0.72 < 0.80", "agreement 0.81 < 0.85"]


def test_out_of_range_inputs_clamped():
    assert apply_curve([(0.0, 0.0), (1.0, 1.0)], 1.0000002) == 1.0
    assert apply_curve([(0.0, 0.0), (1.0, 1.0)], -0.0) == 0.0
    nan = [S(noul(0.1), noul(0.2), 0), S(noul(math.nan), noul(0.5), 1), S(noul(0.9), noul(0.8), 2)]
    assert fit_question("noul", nan)["_"] == [(0.2, 0.1), (0.8, 0.9)]
    knots = fit_question("noul", [S(noul(1.0000002), noul(-0.0))])
    assert 0.0 <= knots["_"][0][1] <= 1.0
