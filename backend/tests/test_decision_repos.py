"""Decision settings, question registry and sample storage."""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from app.decisions.fingerprint import fingerprint
from app.decisions.questions_repo import QuestionsRepository
from app.decisions import router_core
from app.decisions.router_core import ChainEntry
from app.decisions.schema import Question
from app.decisions.settings_repo import SettingsRepository
from app.repositories.user_provider_repo import UserProviderRepository

from .decision_fakes import fake_decision_registry  # noqa: F401
from .test_decisions_endpoint import _body, client, keys, uid  # noqa: F401


def _q(text_: str = "¿Es un cobro duplicado?") -> Question:
    return Question(type="noul", instructions=text_, criteria={"true": "sí", "false": "no"})


async def test_settings_defaults(session, regular_user):
    s = await SettingsRepository(session).get(regular_user.id)
    assert s.chain == []
    assert s.shadow_rate == 0.10 and s.shadow_target == 500
    assert s.shadow_maintenance_rate == 0.01 and s.shadow_daily_cap == 1000
    assert s.approve_min_n == 200 and s.approve_min_agreement == 0.85
    assert s.paid_calibration_cap_usd == 0


async def test_settings_put_roundtrip(session, regular_user):
    repo = SettingsRepository(session)
    s = await repo.put(regular_user.id, shadow_rate=0.25,
                       chain=[ChainEntry("jev-1.14", ["typesafe"]), ChainEntry("clef-flash")])
    assert s.shadow_rate == 0.25 and s.approve_min_n == 200
    assert [(e.model, e.providers) for e in s.chain] == [("jev-1.14", ["typesafe"]), ("clef-flash", None)]
    s = await repo.put(regular_user.id, shadow_target=100)
    assert s.shadow_target == 100 and s.shadow_rate == 0.25 and len(s.chain) == 2


async def test_touch_concurrent_same_fp(sessionmaker, regular_user):
    q = _q()
    fp = fingerprint(q)

    async def one():
        async with sessionmaker() as s:
            await QuestionsRepository(s).touch(regular_user.id, fp, q, "dup", "p")
            await s.commit()

    await asyncio.gather(one(), one())
    async with sessionmaker() as s:
        rows = (await s.execute(text(
            "SELECT request_count FROM decision_questions WHERE user_id=:u"),
            {"u": regular_user.id})).all()
    assert len(rows) == 1 and rows[0][0] == 2


async def test_changed_text_links_superseded(session, regular_user):
    repo = QuestionsRepository(session)
    old, new = _q("v1"), _q("v2")
    await repo.touch(regular_user.id, fingerprint(old), old, "dup", "p")
    await repo.touch(regular_user.id, fingerprint(new), new, "dup", "p")
    other = _q("otro perfil")
    await repo.touch(regular_user.id, fingerprint(other), other, "dup", "q")
    rows = dict((await session.execute(text(
        "SELECT fingerprint, superseded_by FROM decision_questions WHERE user_id=:u"),
        {"u": regular_user.id})).all())
    assert rows[fingerprint(old)] == fingerprint(new)
    assert rows[fingerprint(new)] is None and rows[fingerprint(other)] is None


async def test_holdout_fraction(session, regular_user):
    it = iter(i / 100 for i in range(100))
    repo = QuestionsRepository(session)
    n = await repo.add_samples(regular_user.id, "q_x", "a", "b",
                               [({"i": i}, {"i": i}) for i in range(100)], "shadow",
                               rng=lambda: next(it))
    assert n == 100
    assert len(await repo.samples(regular_user.id, "q_x", "a", "b", holdout=True)) == 20
    assert len(await repo.samples(regular_user.id, "q_x", "a", "b", holdout=False)) == 80
    assert await repo.count_samples(regular_user.id, "q_x", "a", "b") == 100


async def test_purge_keeps_last_5000_per_pair(session, regular_user):
    repo = QuestionsRepository(session)
    await repo.add_samples(regular_user.id, "q_x", "a", "b",
                           [({"i": i}, {"i": i}) for i in range(5003)], "shadow")
    await repo.add_samples(regular_user.id, "q_x", "a", "c", [({"i": 0}, {"i": 0})], "shadow")
    assert await repo.purge_samples() == 3
    kept = await repo.samples(regular_user.id, "q_x", "a", "b", limit=6000)
    assert len(kept) == 5000
    assert sorted(s.ref_answer["i"] for s in kept)[0] == 3
    assert await repo.count_samples(regular_user.id, "q_x", "a", "c") == 1


async def test_endpoint_registers_questions(client, keys, fake_decision_registry, sessionmaker, uid):  # noqa: F811
    r = await client.post("/typesafe/v1/systemone", json=_body(freeai={"profile": "producto-v2"}))
    assert r.status_code == 200, r.text
    async with sessionmaker() as s:
        rows = (await s.execute(text(
            "SELECT last_id, profile, request_count FROM decision_questions WHERE user_id=:u"),
            {"u": uid})).all()
    assert len(rows) == 3
    assert {r[1] for r in rows} == {"producto-v2"} and {r[2] for r in rows} == {1}


async def _rows(sessionmaker, uid):
    async with sessionmaker() as s:
        return (await s.execute(text(
            "SELECT last_id, request_count FROM decision_questions WHERE user_id=:u"),
            {"u": uid})).all()


async def test_settings_chain_drives_principal(client, keys, fake_decision_registry,  # noqa: F811
                                               sessionmaker, uid):
    # Default chain would pick clef-flash on cloudflare.
    r = await client.post("/typesafe/v1/systemone", json=_body(model="freeai"))
    assert r.json()["freeai"]["reference_model"] == "clef-flash"
    async with sessionmaker() as s:
        await SettingsRepository(s).put(uid, chain=[ChainEntry("jev-1.14", ["openrouter"])])
        await s.commit()
    fake_decision_registry.calls.clear()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="freeai"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["reference_model"] == "jev-1.14"
    assert r.json()["freeai"]["provider"] == "openrouter"
    assert [c.provider for c in fake_decision_registry.calls] == ["openrouter"]


async def test_empty_chain_uses_default_chain(client, keys, fake_decision_registry,  # noqa: F811
                                              sessionmaker, uid):
    async with sessionmaker() as s:
        await SettingsRepository(s).put(uid, chain=[], shadow_rate=0.3)
        await s.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="freeai"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "cloudflare"


async def test_touch_failure_does_not_break_answer(client, keys, fake_decision_registry,  # noqa: F811
                                                   sessionmaker, uid, monkeypatch):
    async def boom(self, *a, **k):
        raise RuntimeError("registry down")
    monkeypatch.setattr(QuestionsRepository, "touch", boom)
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    assert await _rows(sessionmaker, uid) == []


async def test_non_normalizable_question_not_registered(session, regular_user):
    from app.decisions.router_core import _register_questions
    from app.decisions.schema import DecisionRequest, FreeAIControls
    req = DecisionRequest(state="x", questions={
        "ok": {"type": "noul", "instructions": "a", "criteria": {}},
        "weird": {"type": "box", "instructions": "x", "criteria": {}},
    })
    await _register_questions(session, regular_user.id, req, FreeAIControls())
    rows = (await session.execute(text(
        "SELECT last_id FROM decision_questions WHERE user_id=:u"), {"u": regular_user.id})).all()
    assert [r[0] for r in rows] == ["ok"]


async def test_shadow_strategy_does_not_touch_questions(client, keys, fake_decision_registry,  # noqa: F811
                                                        sessionmaker, uid):
    import httpx
    from app.decisions import router_core
    from app.decisions.schema import DecisionRequest, FreeAIControls
    req = DecisionRequest(**_body())
    async with sessionmaker() as s, httpx.AsyncClient() as http:
        await router_core.decide(s, uid, req, FreeAIControls(), client=http,
                                 strategy="decision_shadow")
    assert await _rows(sessionmaker, uid) == []
    async with sessionmaker() as s, httpx.AsyncClient() as http:
        await router_core.decide(s, uid, req, FreeAIControls(), client=http)
    assert len(await _rows(sessionmaker, uid)) == 3


# ── routes with a data-use notice are manual only ────────────────────────────

async def _openrouter_only(seeded_session, uid):
    await UserProviderRepository(seeded_session).upsert(uid, "openrouter", api_key="k")
    await seeded_session.commit()


async def test_default_chain_skips_data_use_routes(seeded_session, uid):  # noqa: F811
    # Only an OpenRouter key: its one free decision route is Nemotron, which logs use.
    await _openrouter_only(seeded_session, uid)
    assert await router_core.default_chain(seeded_session, uid) == []


async def test_nemotron_by_hand_uses_free_route(client, fake_decision_registry,  # noqa: F811
                                                sessionmaker, seeded_session, uid):
    await _openrouter_only(seeded_session, uid)
    async with sessionmaker() as s:
        await SettingsRepository(s).put(uid, chain=[ChainEntry("nemotron-3.5-decision-8b")])
        await s.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body(model="freeai"))
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "openrouter"
    assert [c.model for c in fake_decision_registry.calls] == ["nvidia/nemotron-3.5-decision-8b:free"]
