"""``POST /api/decisions/providers/{name}/test`` and catalog exposure."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.auth import CurrentUser
from app.main import app
from app.providers.base import ErrorKind, ProviderError
from app.repositories.user_provider_repo import UserProviderRepository
from app.security import get_current_user

from .decision_fakes import FakeState, fake_decision_registry  # noqa: F401


@pytest_asyncio.fixture
async def client(seeded_session, sessionmaker, regular_user):
    app.state.sessionmaker = sessionmaker
    from app.orchestrator import Orchestrator
    app.state.orchestrator = Orchestrator()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id=regular_user.id, username="testuser", role="user")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_current_user, None)
    await app.state.orchestrator.aclose()


async def _key(session, uid, name, **kw):
    await UserProviderRepository(session).upsert(uid, name, api_key=f"key-{name}", **kw)
    await session.commit()


@pytest.mark.asyncio
async def test_provider_test_ok(client, seeded_session, regular_user, fake_decision_registry):
    # typesafe is paid-only: the test must still reach it.
    await _key(seeded_session, regular_user.id, "typesafe")
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True, j
    assert j["model"] == "jev-1.14"
    assert isinstance(j["latency_ms"], int)
    assert j["message"] == "key is valid, model jev-1.14 answers"
    call = fake_decision_registry.calls_to("typesafe")[0]
    assert call.req.state == "Fontana test"
    assert [q.type for q in call.req.questions.values()] == ["noul"]


@pytest.mark.asyncio
async def test_provider_test_leaves_no_question_or_shadow(client, seeded_session, sessionmaker,
                                                         regular_user, fake_decision_registry):
    from sqlalchemy import text as sqltext
    from app.decisions.router_core import ChainEntry as CE
    from app.decisions.settings_repo import SettingsRepository as SR
    uid = regular_user.id
    await _key(seeded_session, uid, "typesafe")
    await _key(seeded_session, uid, "liquid")
    await SR(seeded_session).put(uid, chain=[CE("jev-1.14"), CE("d1.2")], shadow_rate=1.0)
    await seeded_session.commit()
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 200 and r.json()["ok"] is True
    async with sessionmaker() as s:
        assert (await s.execute(sqltext("SELECT count(*) FROM decision_questions"))).scalar_one() == 0
        assert (await s.execute(sqltext("SELECT count(*) FROM decision_jobs"))).scalar_one() == 0
        strategies = (await s.execute(sqltext("SELECT strategy FROM usage_events"))).scalars().all()
    assert strategies == ["decision_test"]


@pytest.mark.asyncio
async def test_provider_test_uses_users_extra(client, seeded_session, regular_user,
                                              fake_decision_registry):
    await _key(seeded_session, regular_user.id, "cloudflare", extra={"account_id": "acc"})
    r = await client.post("/api/decisions/providers/cloudflare/test")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["model"] == "clef-flash"


@pytest.mark.asyncio
async def test_provider_test_auth_error_reported(client, seeded_session, regular_user,
                                                 fake_decision_registry):
    await _key(seeded_session, regular_user.id, "typesafe")
    fake_decision_registry.on(
        "typesafe", ProviderError("typesafe", "clave rechazada", kind=ErrorKind.AUTH, status=401))
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False and j["error_kind"] == "auth"
    assert j["message"]
    assert "key-typesafe" not in r.text


@pytest.mark.asyncio
async def test_provider_test_no_key_404(client, fake_decision_registry):
    r = await client.post("/api/decisions/providers/typesafe/test")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_provider_test_not_a_decision_provider_404(client, seeded_session, regular_user):
    await _key(seeded_session, regular_user.id, "groq")
    r = await client.post("/api/decisions/providers/groq/test")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_catalog_endpoint_exposes_kinds(client):
    items = (await client.get("/api/me/providers/catalog")).json()
    by = {i["name"]: i for i in items}
    assert by["cloudflare"]["kinds"] == ["decision"]
    assert by["cloudflare"]["extra_fields"] == ["account_id"]
    assert by["groq"]["kinds"] == ["chat"]


# ───────────── panel API (Task 15) ─────────────

import json  # noqa: E402

from sqlalchemy import text  # noqa: E402

from app.decisions import fingerprint as fpmod  # noqa: E402
from app.decisions import jobs as jobsmod  # noqa: E402
from app.decisions.maps_repo import MapsRepository  # noqa: E402
from app.decisions.questions_repo import QuestionsRepository  # noqa: E402
from app.decisions.router_core import ChainEntry  # noqa: E402
from app.decisions.schema import Question  # noqa: E402
from app.decisions.settings_repo import SettingsRepository  # noqa: E402

PRINCIPAL, CAND = "jev-1.14", "clef-flash"
GOOD = {"n": 250, "rank_corr": 0.95, "agreement": 0.95}


async def _setup(session, uid, chain=True):
    await _key(session, uid, "typesafe")
    await _key(session, uid, "cloudflare", extra={"account_id": "acc"})
    if chain:
        await SettingsRepository(session).put(
            uid, chain=[ChainEntry(PRINCIPAL), ChainEntry(CAND)])
        await session.commit()


async def _question(session, uid, text_="¿Es spam?", qid="q1", profile=None):
    q = Question(type="noul", instructions=text_)
    fp = fpmod.fingerprint(q)
    await QuestionsRepository(session).touch(uid, fp, q, qid, profile)
    await session.commit()
    return fp


async def _samples(session, uid, fp, n, holdout_all=False):
    pairs = [({"type": "noul", "noul": i / n}, {"type": "noul", "noul": i / n}) for i in range(n)]
    await QuestionsRepository(session).add_samples(
        uid, fp, PRINCIPAL, CAND, pairs, "shadow",
        rng=(lambda: 0.0) if holdout_all else (lambda: 1.0))
    await session.commit()


async def _map(session, uid, fp, metrics, n_samples=250):
    mv = await MapsRepository(session).create(
        uid, fp, PRINCIPAL, CAND, {"_": [[0.0, 0.0], [1.0, 1.0]]}, metrics, n_samples)
    await session.commit()
    return mv


def _cand(row, model=CAND):
    return next(c for c in row["candidates"] if c["model"] == model)


def ts_rpd(j):
    return j["usage"]["typesafe"]["rpd"]


@pytest.mark.asyncio
async def test_settings_roundtrip_and_validation(client, seeded_session, regular_user):
    await _setup(seeded_session, regular_user.id, chain=False)
    r = await client.get("/api/decisions/settings")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["shadow_rate"] == 0.10 and j["approve_min_n"] == 200
    models = {m["model"]: m for m in j["routes"]}
    ts = next(x for x in models[PRINCIPAL]["routes"] if x["provider"] == "typesafe")
    assert ts["keyed"] is True and ts["paid"] is True and ts["price"] is not None
    assert models[PRINCIPAL]["keyed"] is True
    assert j["usage"]["typesafe"] == {"requests": 0, "shadow": 0, "rpd": ts_rpd(j), "units": 0,
                                      "shadow_units": 0, "budget": None}

    r = await client.put("/api/decisions/settings", json={
        "chain": [{"model": PRINCIPAL}, {"model": CAND, "providers": ["cloudflare"]}],
        "shadow_rate": 0.2, "shadow_max_share": 0.3, "approve_min_n": 100,
        "confirm_principal_change": True})  # the automatic default principal is clef-flash
    assert r.status_code == 200, r.text
    j = (await client.get("/api/decisions/settings")).json()
    assert [e["model"] for e in j["chain"]] == [PRINCIPAL, CAND]
    assert j["chain"][1]["providers"] == ["cloudflare"]
    assert j["shadow_rate"] == 0.2 and j["shadow_max_share"] == 0.3 and j["approve_min_n"] == 100

    for bad in ({"shadow_rate": 1.5}, {"shadow_rate": -0.1}, {"shadow_max_share": 2},
                {"shadow_maintenance_rate": 1.1}, {"approve_min_rank_corr": -0.5},
                {"approve_min_agreement": 1.01}, {"max_agreement_drop": -0.01},
                {"paid_calibration_cap_usd": -1}, {"shadow_daily_cap": -1},
                {"shadow_target": 0}, {"approve_min_n": 0}):
        r = await client.put("/api/decisions/settings", json=bad)
        assert r.status_code == 400, (bad, r.text)
    for ok in ({"shadow_daily_cap": 0}, {"paid_calibration_cap_usd": 0},
               {"approve_min_rank_corr": 1}, {"shadow_target": 1}):
        r = await client.put("/api/decisions/settings", json=ok)
        assert r.status_code == 200, (ok, r.text)
    # a model without any keyed route
    r = await client.put("/api/decisions/settings", json={"chain": [{"model": "d1.2"}]})
    assert r.status_code == 400
    r = await client.put("/api/decisions/settings", json={"chain": [{"model": "nope"}]})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_principal_change_requires_confirmation(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    fp = await _question(seeded_session, uid)
    await _map(seeded_session, uid, fp, GOOD)
    await MapsRepository(seeded_session).approve(
        uid, fp, PRINCIPAL, CAND, None, "u", await SettingsRepository(seeded_session).get(uid))
    await seeded_session.commit()

    new_chain = {"chain": [{"model": CAND}, {"model": PRINCIPAL}]}
    r = await client.put("/api/decisions/settings", json=new_chain)
    assert r.status_code == 409, r.text
    d = r.json()["detail"]
    assert d["approvals_lost"] == 1 and d["message"]
    # nothing was saved
    assert (await client.get("/api/decisions/settings")).json()["chain"][0]["model"] == PRINCIPAL

    r = await client.put("/api/decisions/settings", json={**new_chain, "confirm_principal_change": True})
    assert r.status_code == 200, r.text
    assert (await client.get("/api/decisions/settings")).json()["chain"][0]["model"] == CAND
    # nothing deleted
    n = (await seeded_session.execute(text("SELECT count(*) FROM decision_approvals"))).scalar_one()
    assert n == 1


@pytest.mark.asyncio
async def test_questions_status_labels(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    f_none = await _question(seeded_session, uid, "uno", "a")
    f_cal = await _question(seeded_session, uid, "dos", "b")
    f_ready = await _question(seeded_session, uid, "tres", "c")
    f_appr = await _question(seeded_session, uid, "cuatro", "d")
    f_susp = await _question(seeded_session, uid, "cinco", "e")
    f_rev = await _question(seeded_session, uid, "seis", "f")
    for f in (f_cal, f_appr, f_susp, f_rev):
        await _samples(seeded_session, uid, f, 50)
    await _samples(seeded_session, uid, f_ready, 250)
    await _map(seeded_session, uid, f_cal, {"n": 50, "rank_corr": 0.9, "agreement": 0.9}, 50)
    await _map(seeded_session, uid, f_ready, GOOD)
    await _map(seeded_session, uid, f_appr, GOOD)
    await _map(seeded_session, uid, f_susp, GOOD)
    maps, st = MapsRepository(seeded_session), await SettingsRepository(seeded_session).get(uid)
    await maps.approve(uid, f_appr, PRINCIPAL, CAND, None, "u", st)
    await maps.suspend(uid, f_susp, PRINCIPAL, CAND, "x", "u")
    await maps.revoke(uid, f_rev, PRINCIPAL, CAND, "x", "u")
    await seeded_session.commit()

    rows = {r["fingerprint"]: r for r in (await client.get("/api/decisions/questions")).json()}
    assert set(rows[f_none]) >= {"fingerprint", "short", "last_id", "profile", "request_count",
                                 "type", "superseded_by", "candidates"}
    assert [c["model"] for c in rows[f_none]["candidates"]] == [CAND]
    assert _cand(rows[f_none])["status"] == "sin_datos"
    c = _cand(rows[f_cal])
    assert c["status"] == "calibrando" and c["n"] == 50 and c["version"] == 1
    assert _cand(rows[f_ready])["status"] == "listo"
    assert _cand(rows[f_appr])["status"] == "aprobado"
    assert _cand(rows[f_appr])["metrics"]["agreement"] == 0.95
    assert _cand(rows[f_susp])["status"] == "suspendido"
    assert _cand(rows[f_rev])["status"] == "revocado"

    one = (await client.get(f"/api/decisions/questions/{f_cal}")).json()
    assert one["instructions"] == "dos" and "criteria" in one and "cut_points" in one
    assert _cand(one)["status"] == "calibrando"
    assert (await client.get("/api/decisions/questions/q_nope")).status_code == 404


@pytest.mark.asyncio
async def test_pair_detail_points_capped_300(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    fp = await _question(seeded_session, uid)
    await _samples(seeded_session, uid, fp, 400)
    await _samples(seeded_session, uid, fp, 20, holdout_all=True)
    await _map(seeded_session, uid, fp, GOOD)
    r = await client.get(f"/api/decisions/pairs/{fp}/{CAND}")
    assert r.status_code == 200, r.text
    j = r.json()
    assert len(j["points"]) == 300
    assert set(j["points"][0]) >= {"x", "y"}
    assert j["approval"] is None and j["knots"]["_"] == [[0.0, 0.0], [1.0, 1.0]]
    assert [v["version"] for v in j["versions"]] == [1]
    assert j["versions"][0]["metrics"]["n"] == 250
    assert j["gate_reasons"] == []


@pytest.mark.asyncio
async def test_approve_gate_409_reasons(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    fp = await _question(seeded_session, uid)
    await _map(seeded_session, uid, fp, {"n": 10, "rank_corr": 0.9, "agreement": 0.9}, 10)
    r = await client.post(f"/api/decisions/pairs/{fp}/{CAND}/approve", json={})
    assert r.status_code == 409
    assert r.json()["detail"]["reasons"]
    assert (await client.get(f"/api/decisions/pairs/{fp}/{CAND}")).json()["gate_reasons"]
    await _map(seeded_session, uid, fp, GOOD)
    r = await client.post(f"/api/decisions/pairs/{fp}/{CAND}/approve", json={"version": 2})
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/decisions/pairs/{fp}/{CAND}")).json()["approval"]["state"] == "approved"
    r = await client.post(f"/api/decisions/pairs/{fp}/{CAND}/suspend", json={"reason": "bajó"})
    assert r.status_code == 200
    a = (await client.get(f"/api/decisions/pairs/{fp}/{CAND}")).json()["approval"]
    assert a["state"] == "suspended" and a["reason"] == "bajó"
    assert (await client.post(f"/api/decisions/pairs/{fp}/{CAND}/revoke", json={"reason": "x"})).status_code == 200
    assert (await client.post(f"/api/decisions/pairs/{fp}/{CAND}/revoke", json={})).status_code == 422


@pytest.mark.asyncio
async def test_seed_from_never_approves(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    old = await _question(seeded_session, uid, "viejo", "same")
    new = await _question(seeded_session, uid, "nuevo", "same")
    # no map on the old pair yet
    assert (await client.post(f"/api/decisions/pairs/{new}/{CAND}/seed-from/{old}")).status_code == 404
    await _map(seeded_session, uid, old, GOOD)
    r = await client.post(f"/api/decisions/pairs/{new}/{CAND}/seed-from/{old}")
    assert r.status_code == 200, r.text
    assert r.json() == {"version": 1}
    j = (await client.get(f"/api/decisions/pairs/{new}/{CAND}")).json()
    assert j["versions"][0]["n_samples"] == 0
    assert j["versions"][0]["metrics"] == {"seeded_from": old}
    assert j["approval"] is None
    assert (await client.post(f"/api/decisions/pairs/{new}/{CAND}/approve", json={})).status_code == 409
    assert (await client.get(f"/api/decisions/pairs/{new}/{CAND}")).json()["approval"] is None
    # already has versions
    assert (await client.post(f"/api/decisions/pairs/{new}/{CAND}/seed-from/{old}")).status_code == 409


@pytest.mark.asyncio
async def test_pair_unknown_candidate_404(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    fp = await _question(seeded_session, uid)
    base = f"/api/decisions/pairs/{fp}"
    # a chain backup with no data yet still opens (the panel shows "sin datos")
    assert (await client.get(f"{base}/{CAND}")).status_code == 200
    # a model that is neither in the chain nor has pair data
    for method, url, body in (("get", f"{base}/d1.2", None),
                              ("post", f"{base}/d1.2/approve", {}),
                              ("post", f"{base}/d1.2/suspend", {"reason": "x"}),
                              ("post", f"{base}/d1.2/revoke", {"reason": "x"}),
                              ("post", f"{base}/nope/seed-from/{fp}", None)):
        r = await getattr(client, method)(url, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (url, r.status_code, r.text)
    n = (await seeded_session.execute(text("SELECT count(*) FROM decision_approvals"))).scalar_one()
    assert n == 0
    # a model removed from the chain keeps its history reachable
    await _samples(seeded_session, uid, fp, 5)
    await SettingsRepository(seeded_session).put(uid, chain=[ChainEntry(PRINCIPAL)])
    await seeded_session.commit()
    assert (await client.get(f"{base}/{CAND}")).status_code == 200


@pytest.mark.asyncio
async def test_cut_points_validation(client, seeded_session, regular_user):
    uid = regular_user.id
    await _setup(seeded_session, uid)
    fp = await _question(seeded_session, uid)
    url = f"/api/decisions/questions/{fp}/cut-points"
    for bad in ([0.0], [1.0], [0.5, 1.5], [], [-0.2]):
        assert (await client.put(url, json={"cut_points": bad})).status_code == 400, bad
    assert (await client.put(url, json={"cut_points": [0.7, 0.3]})).status_code == 200
    assert (await client.get(f"/api/decisions/questions/{fp}")).json()["cut_points"] == [0.3, 0.7]
    assert (await client.put("/api/decisions/questions/q_x/cut-points",
                             json={"cut_points": [0.5]})).status_code == 404


def _line(i=0):
    return json.dumps({"state": f"s{i}", "questions": {"q": {"type": "noul", "instructions": "¿ok?"}}})


@pytest.mark.asyncio
async def test_batch_upload_limits(client, seeded_session, regular_user):
    uid = regular_user.id
    big = "\n".join(_line(i) for i in range(1001))
    r = await client.post("/api/decisions/calibration/batches", content=big,
                          headers={"content-type": "text/plain"})
    assert r.status_code == 400
    r = await client.post("/api/decisions/calibration/batches", content="\n".join([_line(), _line(), "{nope"]))
    assert r.status_code == 400 and "line 3" in r.json()["detail"]
    r = await client.post("/api/decisions/calibration/batches", content="\n".join([_line(), "", _line()]))
    assert r.status_code == 400 and "line 2" in r.json()["detail"]
    r = await client.post("/api/decisions/calibration/batches", content=json.dumps({"state": "x"}))
    assert r.status_code == 400 and "line 1" in r.json()["detail"]
    r = await client.post("/api/decisions/calibration/batches", content="")
    assert r.status_code == 400
    n = (await seeded_session.execute(text("SELECT count(*) FROM decision_batches"))).scalar_one()
    assert n == 0
    ok = "\n".join(_line(i) for i in range(1000)) + "\n"
    r = await client.post("/api/decisions/calibration/batches", content=ok)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 1000
    jobs_n = (await seeded_session.execute(text(
        "SELECT count(*) FROM decision_jobs WHERE kind='batch_item' AND batch_id = :b"),
        {"b": r.json()["id"]})).scalar_one()
    assert jobs_n == 1000


@pytest.mark.asyncio
async def test_batch_upload_byte_cap(client, seeded_session, regular_user):
    # One line far over the cap: 413 before any parsing, nothing stored.
    huge = json.dumps({"state": "x" * (5 * 1024 * 1024), "questions": {
        "q": {"type": "noul", "instructions": "¿ok?"}}})
    r = await client.post("/api/decisions/calibration/batches", content=huge)
    assert r.status_code == 413
    n = (await seeded_session.execute(text("SELECT count(*) FROM decision_batches"))).scalar_one()
    assert n == 0
    # Just under the cap still goes through the line rules.
    r = await client.post("/api/decisions/calibration/batches",
                          content=json.dumps({"state": "x" * 1000, "questions": {
                              "q": {"type": "noul", "instructions": "¿ok?"}}}))
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_batch_progress(client, seeded_session, regular_user):
    r = await client.post("/api/decisions/calibration/batches",
                          content="\n".join(_line(i) for i in range(3)))
    bid = r.json()["id"]
    p = (await client.get(f"/api/decisions/calibration/batches/{bid}")).json()
    assert p == {"total": 3, "done": 0, "failed": 0, "queued": 3}
    job = (await jobsmod.claim(seeded_session, "w", limit=1))[0]
    assert job.payload["state"] and "q" in job.payload["questions"]
    await jobsmod.finish(seeded_session, job.id, {})
    await seeded_session.commit()
    p = (await client.get(f"/api/decisions/calibration/batches/{bid}")).json()
    assert p == {"total": 3, "done": 1, "failed": 0, "queued": 2}
    assert (await client.get("/api/decisions/calibration/batches/9999")).status_code == 404


async def _dead(session, uid, kind, key=None):
    jid = await jobsmod.enqueue(session, uid, kind, {"secret": "x"}, dedupe_key=key)
    await session.execute(text(
        "UPDATE decision_jobs SET status='dead', attempts=5, last_error='boom', payload=NULL, "
        "finished_at=now() WHERE id=:i"), {"i": jid})
    await session.commit()
    return jid


@pytest.mark.asyncio
async def test_dead_jobs_hide_payload_and_retry_rules(client, seeded_session, regular_user):
    uid = regular_user.id
    refit = await _dead(seeded_session, uid, "refit", "k1")
    item = await _dead(seeded_session, uid, "batch_item")
    await jobsmod.enqueue(seeded_session, uid, "shadow", {"secret": "y"})
    await seeded_session.commit()

    r = await client.get("/api/decisions/jobs", params={"status": "dead"})
    assert r.status_code == 200
    rows = r.json()
    assert {x["id"] for x in rows} == {refit, item}
    assert set(rows[0]) >= {"id", "kind", "attempts", "last_error", "created_at"}
    assert "payload" not in rows[0] and "secret" not in r.text
    allrows = (await client.get("/api/decisions/jobs")).json()
    assert len(allrows) == 3 and "secret" not in json.dumps(allrows)

    r = await client.post(f"/api/decisions/jobs/{item}/retry")
    assert r.status_code == 409 and "send the batch again" in r.json()["detail"]
    r = await client.post(f"/api/decisions/jobs/{refit}/retry")
    assert r.status_code == 200, r.text
    st = (await seeded_session.execute(text(
        "SELECT status FROM decision_jobs WHERE id=:i"), {"i": refit})).scalar_one()
    assert st == "queued"
    assert (await client.post("/api/decisions/jobs/99999/retry")).status_code == 404


@pytest.mark.asyncio
async def test_other_users_data_invisible(client, seeded_session, regular_user):
    aid = 1  # the admin created by seeded_session
    assert aid != regular_user.id
    await _setup(seeded_session, aid)
    fp = await _question(seeded_session, aid)
    await _samples(seeded_session, aid, fp, 5)
    await _map(seeded_session, aid, fp, GOOD)
    bid = (await seeded_session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, 1) RETURNING id"),
        {"u": aid})).scalar_one()
    job = await _dead(seeded_session, aid, "refit", "k9")
    await seeded_session.commit()

    assert (await client.get("/api/decisions/questions")).json() == []
    assert (await client.get(f"/api/decisions/questions/{fp}")).status_code == 404
    assert (await client.put(f"/api/decisions/questions/{fp}/cut-points",
                             json={"cut_points": [0.5]})).status_code == 404
    assert (await client.get(f"/api/decisions/pairs/{fp}/{CAND}")).status_code == 404
    assert (await client.post(f"/api/decisions/pairs/{fp}/{CAND}/approve", json={})).status_code in (404, 409)
    assert (await client.get(f"/api/decisions/calibration/batches/{bid}")).status_code == 404
    assert (await client.get("/api/decisions/jobs")).json() == []
    assert (await client.post(f"/api/decisions/jobs/{job}/retry")).status_code == 404
    assert (await client.get("/api/decisions/settings")).json()["chain"] == []


@pytest.mark.asyncio
async def test_malformed_stored_chain_is_422_and_overwritable(client, seeded_session, regular_user):
    from sqlalchemy import text as sqltext
    from app.decisions.settings_repo import SettingsRepository as SR
    uid = regular_user.id
    await _key(seeded_session, uid, "typesafe")
    await SR(seeded_session).put(uid, shadow_rate=0.1)
    await seeded_session.execute(sqltext(
        "UPDATE decision_settings SET chain = CAST(:c AS jsonb) WHERE user_id = :u"),
        {"c": '[{"x": 1}]', "u": uid})
    await seeded_session.commit()
    r = await client.get("/api/decisions/settings")
    assert r.status_code == 422, r.text
    assert "malformed" in r.json()["detail"]
    # writing a valid chain repairs it
    r = await client.put("/api/decisions/settings", json={"chain": [{"model": "jev-1.14"}]})
    assert r.status_code == 200, r.text
    assert [e["model"] for e in r.json()["chain"]] == ["jev-1.14"]


# ── data-use notices ─────────────────────────────────────────────────────────

async def test_catalog_endpoint_exposes_data_use(client):
    r = await client.get("/api/me/providers/catalog")
    assert r.status_code == 200, r.text
    by = {i["name"]: i for i in r.json()}
    assert by["groq"]["data_use"] is None
    assert by["mistral"]["data_use"]["policy"] == "trains_by_default"
    assert by["mistral"]["data_use"]["opt_out_url"].startswith("https://")
    assert by["gemini"]["data_use"]["policy"] == "logged"
    assert by["openrouter"]["data_use"] is None
    nem = next(m for m in by["openrouter"]["decision_models"] if m["id"].startswith("nvidia/nemotron-3.5"))
    assert nem["data_use"]["policy"] == "logged"
    jev = next(m for m in by["openrouter"]["decision_models"] if m["id"] == "typesafe/jev-1.14")
    assert jev["data_use"] is None


async def test_catalog_endpoint_exposes_chat_model_data_use(client):
    by = {i["name"]: i for i in (await client.get("/api/me/providers/catalog")).json()}
    chat = by["openrouter"]["chat_models_data_use"]
    assert chat["nvidia/nemotron-3-super-120b-a12b:free"]["policy"] == "logged"
    assert "nvidia/nemotron-3.5-decision-8b:free" not in chat
    assert by["groq"]["chat_models_data_use"] == {}


async def test_settings_routes_carry_data_use(client, seeded_session, regular_user):
    s = (await client.get("/api/decisions/settings")).json()
    nem = next(e for e in s["routes"] if e["model"] == "nemotron-3.5-decision-8b")
    assert nem["routes"][0]["data_use"]["policy"] == "logged"
    jev = next(e for e in s["routes"] if e["model"] == "jev-1.14")
    assert all("data_use" in r and r["data_use"] is None for r in jev["routes"])
