"""scripts/check_catalog.py must not flag decision routes as missing. No network."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from app.providers.catalog import CATALOG

_path = Path(__file__).resolve().parents[2] / "scripts" / "check_catalog.py"
_spec = importlib.util.spec_from_file_location("check_catalog_script", _path)
check_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_catalog)


def test_main_loop_skips_decision_routes(monkeypatch, capsys):
    chat_ids = {m.id for m in CATALOG["openrouter"].models if "chat" in m.capabilities}
    monkeypatch.setitem(check_catalog.FETCHERS, "openrouter", lambda: chat_ids)
    for name in list(check_catalog.FETCHERS):
        if name != "openrouter":
            monkeypatch.setitem(check_catalog.FETCHERS, name, lambda: None)
    monkeypatch.setattr("sys.argv", ["check_catalog.py"])
    assert check_catalog.main() == 0
    out = capsys.readouterr().out
    assert "MISSING" not in out and "typesafe/jev-1.14" in out
