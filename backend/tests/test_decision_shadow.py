"""Shadow sampling, paid cap, deferral and the queue worker."""
from __future__ import annotations

import asyncio
import datetime as dt

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

from app.decisions import jobs, shadow, worker
from app.decisions.fingerprint import fingerprint
from app.decisions.questions_repo import QuestionsRepository
from app.decisions.router_core import ChainEntry, DecisionOutcome
from app.decisions.schema import DecisionRequest, DecisionResponse, Question, Usage, validate_answers
from app.decisions.settings_repo import DecisionSettings, SettingsRepository
from app.repositories.pricing_repo import ModelPriceDTO, PricingRepository
from app.repositories.rate_repo import RateRepository
from app.repositories.user_provider_repo import UserProviderRepository
from app.repositories.user_repo import UserRepository

from .decision_fakes import FakeState, default_answers, fake_decision_registry  # noqa: F401
from .test_decisions_endpoint import _body, client, keys, uid  # noqa: F401

PRINCIPAL = "clef-flash"   # cloudflare, free
BACKUP = "d1.2"            # liquid, free route
PAID = "jev-1.14"          # typesafe, paid


def _req(**over) -> DecisionRequest:
    body = {"model": PRINCIPAL, "state": "I was charged twice.",
            "questions": {"q1": {"type": "noul", "instructions": "Is the customer upset?"}}}
    body.update(over)
    return DecisionRequest.model_validate(body)


def _outcome(req: DecisionRequest, *, model=PRINCIPAL, position=0, reference=PRINCIPAL,
             backup=False) -> DecisionOutcome:
    answers = validate_answers(req, default_answers(req))
    resp = DecisionResponse(
        model=model, answers=answers, usage=Usage(input_tokens=10, output_tokens=0),
        freeai={"provider": "cloudflare", "reference_model": reference, "fallback_position": position},
    )
    return DecisionOutcome(response=resp, provider="cloudflare", model=model,
                           normalized=False, fallback_position=position, backup=backup)


def _settings(*backups: str, **kw) -> DecisionSettings:
    return DecisionSettings(chain=[ChainEntry(PRINCIPAL), *(ChainEntry(b) for b in backups)], **kw)


@pytest_asyncio.fixture
async def user_id(seeded_session):
    uid_ = (await UserRepository(seeded_session).find_by_username("testadmin")).id
    repo = UserProviderRepository(seeded_session)
    await repo.upsert(uid_, "cloudflare", api_key="k-cf", extra={"account_id": "acc"})
    await repo.upsert(uid_, "liquid", api_key="k-liquid")
    await repo.upsert(uid_, "typesafe", api_key="k-ts")
    await seeded_session.commit()
    return uid_


async def _job_row(session, job_id):
    return (await session.execute(
        text("SELECT * FROM decision_jobs WHERE id=:i"), {"i": job_id})).mappings().one()


async def _enqueue(session, user_id, *backups: str, req=None, **kw) -> int:
    req = req or _req()
    job_id = await shadow.maybe_enqueue_shadow(
        session, user_id, req, _outcome(req), _settings(*backups, **kw), rng=lambda: 0.0)
    await session.commit()
    assert job_id is not None
    return job_id


async def _claim_one(session, worker_id="w1") -> jobs.Job:
    [job] = await jobs.claim(session, worker_id)
    await session.commit()
    return job


async def _run(session, job, client_, worker_id="w1") -> dict:
    result = await shadow.run_shadow_job(session, job, client=client_, worker_id=worker_id)
    await session.commit()
    return result


@pytest_asyncio.fixture
async def http():
    async with httpx.AsyncClient() as c:
        yield c


# ───────────── enqueue decision ─────────────

async def test_learning_rate_then_maintenance(session, user_id):
    req = _req()
    settings = _settings(BACKUP, shadow_rate=0.10, shadow_target=500, shadow_maintenance_rate=0.01)
    out = _outcome(req)
    assert await shadow.maybe_enqueue_shadow(session, user_id, req, out, settings, rng=lambda: 0.05)
    assert await shadow.maybe_enqueue_shadow(session, user_id, req, out, settings, rng=lambda: 0.5) is None

    fp = fingerprint(req.questions["q1"])
    pair = ({"type": "noul", "noul": 0.5}, {"type": "noul", "noul": 0.4})
    await QuestionsRepository(session).add_samples(user_id, fp, PRINCIPAL, BACKUP, [pair] * 500, "shadow")
    await session.commit()
    assert await shadow.maybe_enqueue_shadow(session, user_id, req, out, settings, rng=lambda: 0.05) is None
    assert await shadow.maybe_enqueue_shadow(session, user_id, req, out, settings, rng=lambda: 0.005)


async def test_payload_shape(session, user_id):
    job_id = await _enqueue(session, user_id, BACKUP)
    p = (await _job_row(session, job_id))["payload"]
    assert set(p) == {"state", "questions", "reference_model", "ref_answers", "candidates"}
    assert p["reference_model"] == PRINCIPAL
    assert p["candidates"] == [{"model": BACKUP, "providers": None}]
    assert p["ref_answers"]["q1"]["type"] == "noul"


async def test_no_shadow_when_fallback_answered(session, user_id):
    req = _req()
    out = _outcome(req, model="d1.2", position=1, backup=True)
    assert await shadow.maybe_enqueue_shadow(
        session, user_id, req, out, _settings(BACKUP), rng=lambda: 0.0) is None


async def test_no_shadow_when_principal_has_no_key(client, seeded_session, uid, fake_decision_registry):  # noqa: F811
    """With no route for the principal the first backup is served at position 0.
    Its answer must not become the principal's reference sample."""
    repo = UserProviderRepository(seeded_session)
    await repo.upsert(uid, "liquid", api_key="k-liquid")
    await SettingsRepository(seeded_session).put(
        uid, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)],
        shadow_rate=1.0, shadow_maintenance_rate=1.0)
    await seeded_session.commit()
    r = await client.post("/typesafe/v1/systemone", json={
        "model": PRINCIPAL, "state": "x", "freeai": {"fallback": "any"},
        "questions": {"q1": {"type": "noul", "instructions": "Upset?"}}})
    assert r.status_code == 200, r.text
    assert r.json()["freeai"]["provider"] == "liquid"
    assert (await seeded_session.execute(text("SELECT count(*) FROM decision_jobs"))).scalar_one() == 0


async def test_no_shadow_for_non_normalizable(session, user_id):
    req = _req(questions={"q1": {"type": "box", "instructions": "where?"}})
    out = _outcome(req)
    assert await shadow.maybe_enqueue_shadow(
        session, user_id, req, out, _settings(BACKUP), rng=lambda: 0.0) is None


async def test_no_shadow_without_backups(session, user_id):
    req = _req()
    assert await shadow.maybe_enqueue_shadow(
        session, user_id, req, _outcome(req), _settings(), rng=lambda: 0.0) is None


# ───────────── running a shadow job ─────────────

async def test_shadow_job_stores_samples_and_clears_payload(
        session, user_id, fake_decision_registry, http):
    req = _req(questions={
        "q1": {"type": "noul", "instructions": "Upset?"},
        "q2": {"type": "noul", "instructions": "Refund asked?"}})
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP, req=req)
    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result == {"samples": 2, "skipped": {}}
    await jobs.finish(session, job.id, result, worker_id="w1")
    await session.commit()

    row = await _job_row(session, job_id)
    assert row["status"] == "done" and row["payload"] is None
    repo = QuestionsRepository(session)
    for q in req.questions.values():
        assert await repo.count_samples(user_id, fingerprint(q), PRINCIPAL, BACKUP) == 1
    usage = (await session.execute(text(
        "SELECT strategy, provider_name, model FROM usage_events"))).all()
    assert [tuple(r) for r in usage] == [("decision_shadow", "liquid", "d1.2")]
    assert [c.provider for c in fake_decision_registry.calls] == ["liquid"]


async def test_shadow_defers_without_quota(session, user_id, fake_decision_registry, http, monkeypatch):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP)

    async def refuse(self, *a, **k):
        return None
    monkeypatch.setattr(RateRepository, "try_reserve_shadow", refuse)

    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result["samples"] == 0 and "deferred" in result
    row = await _job_row(session, job_id)
    assert row["status"] == "queued" and row["attempts"] == 0 and row["worker_id"] is None
    delta = (row["run_after"] - dt.datetime.now(dt.timezone.utc)).total_seconds()
    assert 14 * 60 < delta <= 15 * 60
    assert fake_decision_registry.calls == []


async def _price(session, provider="typesafe", model=PAID, usd=0.042):
    await PricingRepository(session).upsert(ModelPriceDTO(provider, model, usd, 0.0))
    await session.commit()


async def test_paid_candidate_dropped_at_enqueue_with_cap_zero(session, user_id):
    req = _req()
    assert await shadow.maybe_enqueue_shadow(
        session, user_id, req, _outcome(req), _settings(PAID), rng=lambda: 0.0) is None
    job_id = await _enqueue(session, user_id, BACKUP, PAID)
    p = (await _job_row(session, job_id))["payload"]
    assert [c["model"] for c in p["candidates"]] == [BACKUP]
    # with a cap the paid candidate is enqueued
    job_id = await _enqueue(session, user_id, PAID, paid_calibration_cap_usd=1.0)
    p = (await _job_row(session, job_id))["payload"]
    assert [c["model"] for c in p["candidates"]] == [PAID]


async def test_paid_candidate_runs_under_cap(session, user_id, fake_decision_registry, http):
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(PAID)], paid_calibration_cap_usd=1.0)
    await session.commit()
    await _price(session)
    await _enqueue(session, user_id, PAID, paid_calibration_cap_usd=1.0)
    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result == {"samples": 1, "skipped": {}}
    assert [c.provider for c in fake_decision_registry.calls] == ["typesafe"]
    assert await shadow.month_paid_spend(session, user_id) > 0


async def test_paid_cap_reached_skips_only_that_candidate(
        session, user_id, fake_decision_registry, http):
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(PAID), ChainEntry(BACKUP)],
        paid_calibration_cap_usd=1.0)
    await session.execute(text(
        "INSERT INTO usage_events (occurred_at, provider_name, model, strategy, outcome, latency_ms, "
        "user_id, cost_usd) VALUES (extract(epoch from now()), 'typesafe', 'jev-1.14', "
        "'decision_shadow', 'success', 1, :u, 1.5)"), {"u": user_id})
    await session.commit()
    await _price(session)
    assert await shadow.month_paid_spend(session, user_id) == 1.5
    job_id = await _enqueue(session, user_id, PAID, BACKUP, paid_calibration_cap_usd=1.0)
    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result == {"samples": 1, "skipped": {PAID: "paid_cap"}}   # not deferred
    assert [c.provider for c in fake_decision_registry.calls] == ["liquid"]
    await jobs.finish(session, job.id, result, worker_id="w1")
    await session.commit()
    assert (await _job_row(session, job_id))["status"] == "done"


async def test_unpriced_paid_route_is_blocked(session, user_id, fake_decision_registry, http):
    """Without a price the call would record cost NULL and the cap would never see it."""
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(PAID), ChainEntry(BACKUP)],
        paid_calibration_cap_usd=5.0)
    await session.commit()
    await _enqueue(session, user_id, PAID, BACKUP, paid_calibration_cap_usd=5.0)
    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result == {"samples": 1, "skipped": {PAID: "paid_unpriced"}}
    assert [c.provider for c in fake_decision_registry.calls] == ["liquid"]


async def test_defer_past_max_age_goes_dead(session, user_id, fake_decision_registry, http, monkeypatch):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP)
    await session.execute(text(
        "UPDATE decision_jobs SET created_at = now() - interval '36 days' WHERE id=:i"), {"i": job_id})
    await session.commit()

    async def refuse(self, *a, **k):
        return None
    monkeypatch.setattr(RateRepository, "try_reserve_shadow", refuse)
    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result.get("dead") is True
    row = await _job_row(session, job_id)
    assert row["status"] == "dead" and row["payload"] is None
    assert "deferred too long" in row["last_error"]


async def test_removed_candidate_finishes_done(session, user_id, fake_decision_registry, http):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP)
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL)])
    await session.commit()

    job = await _claim_one(session)
    result = await _run(session, job, http)
    assert result == {"samples": 0, "skipped": {BACKUP: "candidate_unavailable"}}
    await jobs.finish(session, job.id, result, worker_id="w1")
    await session.commit()
    row = await _job_row(session, job_id)
    assert row["status"] == "done" and row["result"]["skipped"] == {BACKUP: "candidate_unavailable"}
    assert fake_decision_registry.calls == []


async def test_deferral_keeps_finished_candidates_out_of_payload(
        session, user_id, fake_decision_registry, http, monkeypatch):
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP), ChainEntry("clef")])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP, "clef")

    async def refuse_cloudflare(self, user_id, provider, *a, **k):
        if provider == "cloudflare":
            return None
        return await real(self, user_id, provider, *a, **k)
    real = RateRepository.try_reserve_shadow
    monkeypatch.setattr(RateRepository, "try_reserve_shadow", refuse_cloudflare)
    job = await _claim_one(session)
    result = await _run(session, job, http)       # BACKUP runs, clef has no quota
    assert result["samples"] == 1 and "deferred" in result
    row = await _job_row(session, job_id)
    assert row["status"] == "queued"
    assert [c["model"] for c in row["payload"]["candidates"]] == ["clef"]


# ───────────── worker loop ─────────────

async def test_worker_loop_processes_and_stops(sessionmaker, session, user_id, fake_decision_registry):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP)

    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_worker(
        sessionmaker, worker_id="wk", poll_seconds=0.05, stop=stop))
    try:
        for _ in range(200):
            async with sessionmaker() as s:
                row = await _job_row(s, job_id)
            if row["status"] == "done":
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
    assert row["status"] == "done" and row["payload"] is None and row["result"]["samples"] == 1


async def test_worker_fails_job_on_exception(sessionmaker, session, user_id, monkeypatch):
    job_id = await jobs.enqueue(session, user_id, "shadow", {"state": "x"})
    await session.commit()
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_worker(
        sessionmaker, worker_id="wk", poll_seconds=0.05, stop=stop))
    try:
        for _ in range(200):
            async with sessionmaker() as s:
                row = await _job_row(s, job_id)
            if row["last_error"]:
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
    assert row["status"] == "queued" and row["attempts"] == 1 and row["last_error"]


# ───────────── real traffic is never affected ─────────────

async def test_shadow_enqueued_after_real_request(client, keys, uid, sessionmaker, fake_decision_registry):
    async with sessionmaker() as s:
        await SettingsRepository(s).put(
            uid, chain=[ChainEntry("jev-1.14"), ChainEntry("clef-flash")], shadow_rate=1.0)
        await s.commit()
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    async with sessionmaker() as s:
        rows = (await s.execute(text("SELECT kind, payload FROM decision_jobs"))).all()
    assert [x.kind for x in rows] == ["shadow"]
    assert rows[0].payload["candidates"] == [{"model": "clef-flash", "providers": None}]


async def test_shadow_failure_never_breaks_response(
        client, keys, uid, sessionmaker, fake_decision_registry, monkeypatch):
    async with sessionmaker() as s:
        await SettingsRepository(s).put(
            uid, chain=[ChainEntry("jev-1.14"), ChainEntry("clef-flash")], shadow_rate=1.0)
        await s.commit()

    async def boom(*a, **k):
        raise RuntimeError("queue down")
    monkeypatch.setattr(jobs, "enqueue", boom)
    r = await client.post("/typesafe/v1/systemone", json=_body())
    assert r.status_code == 200, r.text
    async with sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM decision_jobs"))).scalar_one() == 0


# ───────────── lease and resilience fixes ─────────────

async def _samples(session) -> int:
    return (await session.execute(text("SELECT count(*) FROM decision_samples"))).scalar_one()


async def test_lost_lease_stops_run_without_storing_samples(
        session, user_id, fake_decision_registry, http, monkeypatch):
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP), ChainEntry("d1.3")])
    await session.commit()
    await _enqueue(session, user_id, BACKUP, "d1.3")
    job = await _claim_one(session)

    real = jobs.extend_lease
    calls = {"n": 0}

    async def flaky(s, job_id, worker_id):
        calls["n"] += 1
        return calls["n"] == 1 and await real(s, job_id, worker_id)  # lost before candidate 2
    monkeypatch.setattr(jobs, "extend_lease", flaky)
    with pytest.raises(shadow.LeaseLost):
        await shadow.run_shadow_job(session, job, client=http, worker_id="w1")
    await session.rollback()
    assert [c.model for c in fake_decision_registry.calls] == [BACKUP]
    assert await _samples(session) == 1


async def test_worker_abandons_job_with_lost_lease(
        sessionmaker, session, user_id, fake_decision_registry, monkeypatch):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await _enqueue(session, user_id, BACKUP)

    async def lost(*a, **k):
        return False
    monkeypatch.setattr(jobs, "extend_lease", lost)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_worker(
        sessionmaker, worker_id="wk", poll_seconds=0.05, stop=stop))
    await asyncio.sleep(1.0)
    stop.set()
    await asyncio.wait_for(task, 10)
    async with sessionmaker() as s:
        row = await _job_row(s, job_id)
        assert await _samples(s) == 0
    assert row["status"] == "running" and row["last_error"] is None   # untouched: not ours any more
    assert fake_decision_registry.calls == []


async def test_fail_raising_does_not_stop_worker(
        sessionmaker, session, user_id, fake_decision_registry, monkeypatch):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    bad = await jobs.enqueue(session, user_id, "shadow", {"state": "x"})   # handler raises KeyError
    await session.commit()
    good = await _enqueue(session, user_id, BACKUP)

    async def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(jobs, "fail", boom)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run_worker(
        sessionmaker, worker_id="wk", poll_seconds=0.05, stop=stop))
    try:
        for _ in range(200):
            async with sessionmaker() as s:
                row = await _job_row(s, good)
            if row["status"] == "done":
                break
            await asyncio.sleep(0.05)
        assert not task.done()
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
    assert row["status"] == "done"
    async with sessionmaker() as s:
        assert (await _job_row(s, bad))["status"] == "running"   # lease expiry will requeue it


async def test_gauges_updated_by_api_with_worker_off(client, uid, sessionmaker):
    async with sessionmaker() as s:
        for _ in range(3):
            await jobs.enqueue(s, uid, "shadow", {"state": "x"},
                               run_after=dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5))
        await s.commit()
    r = await client.get("/metrics")
    lines = {ln.split()[0]: float(ln.split()[1]) for ln in r.text.splitlines()
             if ln.startswith("freeai_decision_jobs_") or ln.startswith("freeai_decision_oldest")}
    assert lines["freeai_decision_jobs_queued"] == 3.0
    assert lines["freeai_decision_jobs_dead"] == 0.0
    assert lines["freeai_decision_oldest_job_age_seconds"] >= 5.0


# ───────────── batch items: paid gate, question registry ─────────────

def _batch_payload(n_questions=1) -> dict:
    return {"state": "I was charged twice.",
            "questions": {f"q{i}": {"type": "noul", "instructions": f"Upset {i}?"}
                          for i in range(n_questions)}}


async def _run_batch(session, client_, worker_id="w1") -> tuple[jobs.Job, dict]:
    job = await _claim_one(session, worker_id)
    result = await shadow.run_batch_item(session, job, client=client_, worker_id=worker_id)
    await session.commit()
    return job, result


async def test_batch_principal_gated_on_chosen_route(session, user_id, fake_decision_registry, http):
    """The principal may name a paid route too; the free one is chosen, so the cap
    (0) must not defer the item."""
    await UserProviderRepository(session).upsert(user_id, "openrouter", api_key="k-or")
    await SettingsRepository(session).put(user_id, chain=[
        ChainEntry(PRINCIPAL, ["cloudflare", "openrouter"]), ChainEntry(BACKUP)])
    await session.commit()
    job_id = await jobs.enqueue(session, user_id, "batch_item", _batch_payload())
    await session.commit()
    job, result = await _run_batch(session, http)
    assert result == {"samples": 1, "skipped": {}}
    assert [c.provider for c in fake_decision_registry.calls] == ["cloudflare", "liquid"]


async def test_batch_paid_only_principal_cap_zero_goes_dead(session, user_id, fake_decision_registry, http):
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PAID), ChainEntry(BACKUP)])
    await session.commit()
    bid = (await session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, 1) RETURNING id"),
        {"u": user_id})).scalar_one()
    job_id = await jobs.enqueue(session, user_id, "batch_item", _batch_payload(), batch_id=bid)
    await session.commit()
    _, result = await _run_batch(session, http)
    assert result["dead"] is True and fake_decision_registry.calls == []
    row = await _job_row(session, job_id)
    assert row["status"] == "dead" and row["payload"] is None and row["last_error"] == "paid cap reached"
    failed = (await session.execute(text(
        "SELECT failed FROM decision_batches WHERE id=:b"), {"b": bid})).scalar_one()
    assert failed == 1


async def test_batch_paid_principal_cap_reached_defers_to_next_month(
        session, user_id, fake_decision_registry, http):
    await SettingsRepository(session).put(
        user_id, chain=[ChainEntry(PAID), ChainEntry(BACKUP)], paid_calibration_cap_usd=1.0)
    await session.execute(text(
        "INSERT INTO usage_events (occurred_at, provider_name, model, strategy, outcome, latency_ms, "
        "user_id, cost_usd) VALUES (extract(epoch from now()), 'typesafe', 'jev-1.14', "
        "'decision_shadow', 'success', 1, :u, 1.5)"), {"u": user_id})
    await session.commit()
    await _price(session)
    job_id = await jobs.enqueue(session, user_id, "batch_item", _batch_payload())
    await session.commit()
    _, result = await _run_batch(session, http)
    assert "deferred" in result and "dead" not in result
    row = await _job_row(session, job_id)
    now = dt.datetime.now(dt.timezone.utc)
    nxt = dt.datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=dt.timezone.utc)
    assert row["status"] == "queued" and row["run_after"] == nxt and row["last_error"] == "paid cap reached"
    assert fake_decision_registry.calls == []


async def test_batch_run_registers_questions_and_refit_makes_a_map(
        session, user_id, fake_decision_registry, http):
    from app.decisions import maps_repo
    from app.decisions.maps_repo import MapsRepository
    await SettingsRepository(session).put(user_id, chain=[ChainEntry(PRINCIPAL), ChainEntry(BACKUP)])
    await session.commit()
    await jobs.enqueue(session, user_id, "batch_item", _batch_payload())
    await session.commit()
    job, result = await _run_batch(session, http)
    assert result["samples"] == 1
    await jobs.finish(session, job.id, result, worker_id="w1")
    # holdout is drawn at random: keep the only sample in the fit set
    await session.execute(text("UPDATE decision_samples SET holdout = false"))
    await session.commit()

    assert await maps_repo.schedule_hourly_refits(session) == 1
    await session.commit()
    [refit] = await jobs.claim(session, "w1")
    await session.commit()
    out = await maps_repo.run_refit(session, refit)
    await session.commit()
    assert out.get("version") == 1, out
    fp = fingerprint(Question(type="noul", instructions="Upset 0?"))
    assert (await MapsRepository(session).latest(user_id, fp, PRINCIPAL, BACKUP)).version == 1


# ───────────── shadow reservations: refusal and refunds ─────────────

async def _shadow_decide(session, user_id, http, model=PRINCIPAL, provider="cloudflare"):
    from app.decisions import router_core
    from app.decisions.schema import FreeAIControls
    return await router_core.decide(
        session, user_id, _req(model=model), FreeAIControls(), client=http,
        strategy="decision_shadow", principal=ChainEntry(model, [provider]))


async def _budget(session):
    row = (await session.execute(text(
        "SELECT COALESCE(sum(units),0), COALESCE(sum(shadow_units),0) FROM provider_budget_usage"))).one()
    return tuple(row)


async def _rate_events(session) -> int:
    return (await session.execute(text("SELECT count(*) FROM rate_events"))).scalar_one()


async def test_shadow_budget_refusal_raises_and_releases_rate(session, user_id, fake_decision_registry, http):
    from app.decisions.router_core import ShadowQuotaUnavailable
    await session.execute(text(
        "INSERT INTO provider_budget_usage (user_id, provider_name, day_utc, units) "
        "VALUES (:u, 'cloudflare', (NOW() AT TIME ZONE 'UTC')::date, 9999)"), {"u": user_id})
    await session.commit()
    with pytest.raises(ShadowQuotaUnavailable):
        await _shadow_decide(session, user_id, http)
    assert await _rate_events(session) == 0
    assert await _budget(session) == (9999, 0)
    assert fake_decision_registry.calls == []


async def test_shadow_provider_error_refunds_budget(session, user_id, fake_decision_registry, http):
    from app.decisions.router_core import AllCandidatesFailed
    from app.providers.base import ErrorKind, ProviderError
    fake_decision_registry.on("cloudflare", ProviderError(
        "cloudflare", "boom", kind=ErrorKind.SERVER_ERROR, status=500))
    with pytest.raises(AllCandidatesFailed):
        await _shadow_decide(session, user_id, http)
    units, shadow_units = await _budget(session)
    assert units == 0 and shadow_units == 0


async def test_exception_while_recording_refunds_reservation(
        session, user_id, fake_decision_registry, http, monkeypatch):
    """T7: an exception after the provider answered (recording the outcome) must
    still release the rate reservation and the budget units."""
    from app.repositories.usage_repo import UsageRepository

    async def broken(self, *a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(UsageRepository, "record", broken)
    with pytest.raises(RuntimeError):
        await _shadow_decide(session, user_id, http)
    assert await _rate_events(session) == 0
    units, shadow_units = await _budget(session)
    assert units == 0 and shadow_units == 0


async def test_exception_while_recording_failure_refunds_reservation(
        session, user_id, fake_decision_registry, http, monkeypatch):
    from app.providers.base import ErrorKind, ProviderError
    from app.repositories.usage_repo import UsageRepository
    fake_decision_registry.on("cloudflare", ProviderError(
        "cloudflare", "boom", kind=ErrorKind.SERVER_ERROR, status=500))

    async def broken(self, *a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(UsageRepository, "record", broken)
    with pytest.raises(RuntimeError):
        await _shadow_decide(session, user_id, http)
    assert await _rate_events(session) == 0
    units, shadow_units = await _budget(session)
    assert units == 0 and shadow_units == 0
