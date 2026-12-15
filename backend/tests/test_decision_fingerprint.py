"""Question fingerprint: stable key for calibration maps (no DB needed)."""
import re

from app.decisions.fingerprint import fingerprint, short
from app.decisions.schema import Question


def _q(type="choice", instructions="¿Es interesante?", criteria=None):
    return Question(type=type, instructions=instructions, criteria=criteria)


def test_same_text_different_id_same_fp():
    a = _q(criteria={"si": "x", "no": "y"})
    b = _q(criteria={"si": "x", "no": "y"})
    assert fingerprint(a) == fingerprint(b)


def test_whitespace_normalized():
    assert fingerprint(_q(instructions="¿Es  interesante?\n")) == fingerprint(
        _q(instructions="¿Es interesante?")
    )


def test_whitespace_normalized_recursively_and_in_keys():
    a = _q(criteria={"a  b": "x\n y", "c": {"d": " e  f "}})
    b = _q(criteria={"a b": "x y", "c": {"d": "e f"}})
    assert fingerprint(a) == fingerprint(b)


def test_choice_option_order_irrelevant():
    a = _q(criteria={"a": "uno", "b": "dos", "c": "tres"})
    b = _q(criteria={"c": "tres", "a": "uno", "b": "dos"})
    assert fingerprint(a) == fingerprint(b)


def test_choice_option_change_changes_fp():
    assert fingerprint(_q(criteria={"a": "1", "b": "2"})) != fingerprint(
        _q(criteria={"a": "1", "z": "2"})
    )


def test_choice_colliding_keys_deterministic():
    a = _q(criteria={"a  b": "1", "a b": "2"})
    b = _q(criteria={"a b": "2", "a  b": "1"})
    assert fingerprint(a) == fingerprint(b)


def test_score_order_is_meaningful():
    a = _q(type="score", criteria=["bajo", "alto"])
    b = _q(type="score", criteria=["alto", "bajo"])
    assert fingerprint(a) != fingerprint(b)


def test_type_change_changes_fp():
    assert fingerprint(_q(type="choice")) != fingerprint(_q(type="noul"))


def test_none_fields_do_not_crash():
    fp = fingerprint(Question(type="noul"))
    assert re.fullmatch(r"q_[0-9a-f]{64}", fp)
    assert fp != fingerprint(Question(type="noul", instructions=""))


def test_fp_format():
    assert re.fullmatch(r"q_[0-9a-f]{64}", fingerprint(_q()))


def test_short():
    fp = fingerprint(_q())
    assert short(fp) == fp[2:8] + "…"
