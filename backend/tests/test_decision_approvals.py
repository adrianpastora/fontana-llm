"""Versioned maps, approvals, refits and auto-suspension (spec 5.5)."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.decisions import jobs, maps_repo
from app.decisions.maps_repo import GateNotMet, MapsRepository, run_refit
from app.decisions.questions_repo import QuestionsRepository
from app.decisions.settings_repo import DecisionSettings

FP, REF, CAND = "fp1", "jev-1.14", "clef-flash"
GOOD = {"n": 300, "n_holdout": 60, "agreement": 0.90, "mae": 0.05, "rank_corr": 0.95}


async def _question(session, uid, fp=FP):
    await session.execute(text(
        "INSERT INTO decision_questions (user_id, fingerprint, type, last_id) "
        "VALUES (:u, :fp, 'noul', 'q') ON CONFLICT DO NOTHING"), {"u": uid, "fp": fp})


async def _samples(session, uid, n, fp=FP, ref=REF, cand=CAND):
    await _question(session, uid, fp)
    pairs = [({"type": "noul", "noul": (i % 19 + 1) / 20}, {"type": "noul", "noul": (i % 19 + 1) / 20})
             for i in range(n)]
    # first 4 of every 5 fit, last holdout: deterministic
    it = iter(range(n))
    return await QuestionsRepository(session).add_samples(
        uid, fp, ref, cand, pairs, "shadow", rng=lambda: 0.1 if next(it) % 5 == 4 else 0.9)


def _job(uid, fp=FP, ref=REF, cand=CAND):
    return jobs.Job(1, uid, "refit", {"fp": fp, "reference_model": ref, "candidate_model": cand}, 1, None)


async def _live_jobs(session):
    return (await session.execute(text(
        "SELECT count(*) FROM decision_jobs WHERE kind='refit' AND status IN ('queued','running')"
    ))).scalar_one()


async def _approved(session, uid, metrics=GOOD):
    repo = MapsRepository(session)
    await repo.create(uid, FP, REF, CAND, {"_": [(0, 0), (1, 1)]}, metrics, 300)
    await session.commit()
    return await repo.approve(uid, FP, REF, CAND, None, "ana", DecisionSettings())


async def test_refit_creates_versions(session, regular_user):
    await _samples(session, regular_user.id, 100)
    await session.commit()
    r1 = await run_refit(session, _job(regular_user.id))
    r2 = await run_refit(session, _job(regular_user.id))
    assert (r1["version"], r2["version"]) == (1, 2)
    repo = MapsRepository(session)
    vs = await repo.versions(regular_user.id, FP, REF, CAND)
    assert [v.version for v in vs] == [1, 2]
    assert vs[1].n_samples == 100 and vs[1].metrics["n_holdout"] == 20
    assert vs[1].metrics["agreement"] == 1.0
    assert (await repo.latest(regular_user.id, FP, REF, CAND)).version == 2
    assert (await repo.get(regular_user.id, FP, REF, CAND, 1)).version == 1


async def test_refit_without_samples_is_skipped(session, regular_user):
    await _question(session, regular_user.id)
    assert await run_refit(session, _job(regular_user.id)) == {"skipped": "sin muestras"}
    assert await MapsRepository(session).latest(regular_user.id, FP, REF, CAND) is None


async def test_approve_blocked_by_gates(session, regular_user):
    repo = MapsRepository(session)
    await repo.create(regular_user.id, FP, REF, CAND, {}, {**GOOD, "n": 50}, 50)
    with pytest.raises(GateNotMet) as e:
        await repo.approve(regular_user.id, FP, REF, CAND, None, "ana", DecisionSettings())
    assert any("faltan 150 muestras" in r for r in e.value.reasons)
    assert await repo.approval(regular_user.id, FP, REF, CAND) is None


async def test_approve_without_versions(session, regular_user):
    with pytest.raises(GateNotMet) as e:
        await MapsRepository(session).approve(
            regular_user.id, FP, REF, CAND, None, "ana", DecisionSettings())
    assert e.value.reasons == ["no hay versiones del mapa"]


async def test_approve_ok_then_active_map(session, regular_user):
    a = await _approved(session, regular_user.id)
    assert (a.state, a.map_version, a.updated_by, a.reason) == ("approved", 1, "ana", None)
    am = await MapsRepository(session).active_map(regular_user.id, FP, REF, CAND)
    assert am is not None and am.version == 1


async def test_better_version_auto_advances(session, regular_user, monkeypatch):
    await _approved(session, regular_user.id)
    await _samples(session, regular_user.id, 100)
    await session.commit()
    monkeypatch.setattr(maps_repo.calibration, "metrics",
                        lambda *a, **k: {**GOOD, "agreement": 0.95})
    res = await run_refit(session, _job(regular_user.id))
    repo = MapsRepository(session)
    a = await repo.approval(regular_user.id, FP, REF, CAND)
    assert res["advanced"] and (a.state, a.map_version, a.updated_by) == ("approved", 2, "ana")
    assert (await repo.active_map(regular_user.id, FP, REF, CAND)).version == 2


async def test_worse_version_suspends(session, regular_user, monkeypatch):
    await _approved(session, regular_user.id)
    await _samples(session, regular_user.id, 100)
    await session.commit()
    monkeypatch.setattr(maps_repo.calibration, "metrics",
                        lambda *a, **k: {**GOOD, "agreement": 0.86})
    res = await run_refit(session, _job(regular_user.id))
    repo = MapsRepository(session)
    a = await repo.approval(regular_user.id, FP, REF, CAND)
    assert res["suspended"] and a.state == "suspended"
    assert a.reason == "la versión v2 empeora: coincidencia 90 % → 86 %"
    assert await repo.active_map(regular_user.id, FP, REF, CAND) is None


async def test_small_drop_keeps_approval(session, regular_user, monkeypatch):
    await _approved(session, regular_user.id)
    await _samples(session, regular_user.id, 100)
    await session.commit()
    monkeypatch.setattr(maps_repo.calibration, "metrics",
                        lambda *a, **k: {**GOOD, "agreement": 0.88})
    await run_refit(session, _job(regular_user.id))
    a = await MapsRepository(session).approval(regular_user.id, FP, REF, CAND)
    assert (a.state, a.map_version) == ("approved", 2)


async def test_fails_gates_suspends(session, regular_user, monkeypatch):
    await _approved(session, regular_user.id)
    await _samples(session, regular_user.id, 100)
    await session.commit()
    monkeypatch.setattr(maps_repo.calibration, "metrics",
                        lambda *a, **k: {**GOOD, "n": 120, "agreement": 0.89})
    await run_refit(session, _job(regular_user.id))
    repo = MapsRepository(session)
    a = await repo.approval(regular_user.id, FP, REF, CAND)
    assert a.state == "suspended" and a.map_version == 1
    assert "faltan 80 muestras" in a.reason
    assert await repo.active_map(regular_user.id, FP, REF, CAND) is None


async def test_suspend_and_revoke(session, regular_user):
    repo = MapsRepository(session)
    await _approved(session, regular_user.id)
    a = await repo.suspend(regular_user.id, FP, REF, CAND, "revisar", "ana")
    assert (a.state, a.map_version, a.reason) == ("suspended", 1, "revisar")
    a = await repo.revoke(regular_user.id, FP, REF, CAND, "fuera", "ana")
    assert a.state == "revoked"
    assert await repo.active_map(regular_user.id, FP, REF, CAND) is None


async def test_suspend_without_approval_creates_row(session, regular_user):
    repo = MapsRepository(session)
    a = await repo.suspend(regular_user.id, FP, REF, CAND, "x", "ana")
    assert (a.state, a.map_version) == ("suspended", 0)
    await repo.create(regular_user.id, FP, "otro", CAND, {}, GOOD, 300)
    a = await repo.revoke(regular_user.id, FP, "otro", CAND, "y", "ana")
    assert (a.state, a.map_version) == ("revoked", 1)


async def test_refit_scheduled_after_50_samples_once(session, regular_user):
    uid = regular_user.id
    await _samples(session, uid, 49)
    await maps_repo.maybe_schedule_refit(session, uid, FP, REF, CAND)
    assert await _live_jobs(session) == 0
    await _samples(session, uid, 1)
    await maps_repo.maybe_schedule_refit(session, uid, FP, REF, CAND)
    await _samples(session, uid, 50)
    await maps_repo.maybe_schedule_refit(session, uid, FP, REF, CAND)
    await session.commit()
    assert await _live_jobs(session) == 1
    payload = (await session.execute(text("SELECT payload FROM decision_jobs"))).scalar_one()
    assert payload == {"fp": FP, "reference_model": REF, "candidate_model": CAND}


async def test_samples_before_latest_version_do_not_count(session, regular_user):
    uid = regular_user.id
    await _samples(session, uid, 60)
    await session.commit()
    await run_refit(session, _job(uid))
    await session.commit()
    await maps_repo.maybe_schedule_refit(session, uid, FP, REF, CAND)
    assert await _live_jobs(session) == 0


async def test_hourly_refit_schedules_pairs_with_new_samples(session, regular_user):
    uid = regular_user.id
    await _samples(session, uid, 3, fp="never_fitted")
    await _samples(session, uid, 3, fp="fitted_idle")
    await session.commit()
    await run_refit(session, _job(uid, fp="fitted_idle"))
    await _samples(session, uid, 3, fp="fitted_new")
    await session.commit()
    await run_refit(session, _job(uid, fp="fitted_new"))
    await session.commit()
    await _samples(session, uid, 1, fp="fitted_new")
    await session.commit()
    assert await maps_repo.schedule_hourly_refits(session) == 2
    await session.commit()
    fps = {r[0]["fp"] for r in (await session.execute(text("SELECT payload FROM decision_jobs"))).all()}
    assert fps == {"never_fitted", "fitted_new"}
    assert await maps_repo.schedule_hourly_refits(session) == 0  # dedupe


async def test_principal_change_has_no_active_maps(session, regular_user):
    await _approved(session, regular_user.id)
    repo = MapsRepository(session)
    assert await repo.active_map(regular_user.id, FP, "clef", CAND) is None
    assert await repo.active_map(regular_user.id, FP, REF, CAND) is not None


async def test_worker_handles_refit_and_hourly_wrapper(sessionmaker, regular_user):
    from app.decisions import worker
    assert "refit" in worker.HANDLERS
    async with sessionmaker() as s:
        await _samples(s, regular_user.id, 10)
        await s.commit()
    assert await worker.schedule_hourly_refits(sessionmaker) == 1
