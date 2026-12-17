"""scripts/check_brand.py: finds "FreeAI" in prose, never in identifiers."""
import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_brand.py"


@pytest.fixture(scope="module")
def brand():
    spec = importlib.util.spec_from_file_location("check_brand", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("text", [
    "FreeAI routes your prompt",
    "handled by FreeAI.",
    "FreeAI's gateway",
    "FREE.AI",
])
def test_prose_is_found(brand, text):
    assert brand.find_hits(text) == [1]


@pytest.mark.parametrize("text", [
    "model: freeai-auto",
    "X-FreeAI-Decision",
    "FreeAIControls()",
    "window.FreeAI = {",
    "FreeAI.dataUseNotice",
    "FREEAI_MASTER_KEY",
    "Fontana (formerly FreeAI)",
    "Fontana (antes FreeAI)",
])
def test_identifiers_are_ignored(brand, text):
    assert brand.find_hits(text) == []


def test_hits_report_line_numbers(brand):
    assert brand.find_hits("ok\nFreeAI here\nfreeai-fast\nand FreeAI") == [2, 4]


def test_identifier_counts(brand):
    c = brand.identifier_counts('FreeAI serves `freeai-auto` with X-FreeAI-Decision and "freeai"')
    assert c["freeai-auto"] == 1
    assert c["X-FreeAI-Decision"] == 1
    assert c['"freeai"'] == 1
    assert "FreeAI" not in c
