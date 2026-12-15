"""Postgres job queue: leases, backoff, dead-letter."""
from __future__ import annotations

import asyncio
import datetime as dt

from sqlalchemy import text

from app.decisions import jobs


async def _row(session, job_id):
    return (await session.execute(
        text("SELECT * FROM decision_jobs WHERE id=:i"), {"i": job_id})).mappings().one()


async def _enqueue(session, uid, n=1, kind="shadow", **kw):
    ids = []
    for i in range(n):
        ids.append(await jobs.enqueue(session, uid, kind, {"state": {"i": i}}, **kw))
    await session.commit()
    return ids


async def test_two_workers_never_claim_same(sessionmaker, regular_user):
    async with sessionmaker() as s:
        await _enqueue(s, regular_user.id, 20)

    async def worker(name):
        async with sessionmaker() as s:
            got = await jobs.claim(s, name, 15)
            await s.commit()
            return [j.id for j in got]

    a, b = await asyncio.gather(worker("a"), worker("b"))
    assert not set(a) & set(b)
    assert len(a) + len(b) == 20


async def test_claim_sets_lease_and_attempts(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    [job] = await jobs.claim(session, "w1")
    assert job.id == jid and job.attempts == 1 and job.payload == {"state": {"i": 0}}
    await session.commit()
    r = await _row(session, jid)
    assert r["status"] == "running" and r["worker_id"] == "w1" and r["locked_until"] is not None


async def test_expired_lease_requeued(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    await jobs.claim(session, "w1")
    assert await jobs.claim(session, "w2") == []
    await session.execute(text(
        "UPDATE decision_jobs SET locked_until = now() - interval '1 second' WHERE id=:i"), {"i": jid})
    [job] = await jobs.claim(session, "w2")
    assert job.id == jid and job.attempts == 2


async def test_fifth_failure_is_dead_and_payload_cleared(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    for n in range(1, jobs.MAX_ATTEMPTS + 1):
        await session.execute(text("UPDATE decision_jobs SET run_after = now() WHERE id=:i"), {"i": jid})
        [job] = await jobs.claim(session, "w")
        assert job.attempts == n
        await jobs.fail(session, job, f"boom {n}")
        r = await _row(session, jid)
        if n < jobs.MAX_ATTEMPTS:
            assert r["status"] == "queued" and r["payload"] is not None
            assert r["run_after"] > dt.datetime.now(dt.timezone.utc)
    assert r["status"] == "dead" and r["payload"] is None
    assert r["last_error"] == "boom 5" and r["finished_at"] is not None


async def test_dead_job_counts_in_batch_failed(session, regular_user):
    bid = (await session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, 1) RETURNING id"),
        {"u": regular_user.id})).scalar_one()
    [jid] = await _enqueue(session, regular_user.id, kind="batch_item", batch_id=bid)
    await session.execute(text("UPDATE decision_jobs SET attempts = 4 WHERE id=:i"), {"i": jid})
    [job] = await jobs.claim(session, "w")
    await jobs.fail(session, job, "x")
    row = (await session.execute(text("SELECT done, failed FROM decision_batches WHERE id=:b"),
                                 {"b": bid})).one()
    assert tuple(row) == (0, 1)


def test_backoff_schedule():
    assert [jobs.backoff_seconds(n) for n in range(1, 9)] == [30, 60, 120, 240, 480, 960, 1920, 3600]


async def test_finish_clears_payload_and_counts_batch(session, regular_user):
    bid = (await session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, 1) RETURNING id"),
        {"u": regular_user.id})).scalar_one()
    [jid] = await _enqueue(session, regular_user.id, kind="batch_item", batch_id=bid)
    await jobs.claim(session, "w")
    await jobs.finish(session, jid, {"ok": True})
    r = await _row(session, jid)
    assert r["status"] == "done" and r["payload"] is None and r["result"] == {"ok": True}
    assert r["finished_at"] is not None
    done = (await session.execute(text("SELECT done FROM decision_batches WHERE id=:b"),
                                  {"b": bid})).scalar_one()
    assert done == 1


async def test_dedupe_key_single_live_job(session, regular_user):
    uid = regular_user.id
    first = await jobs.enqueue(session, uid, "refit", None, dedupe_key="pair-1")
    assert first is not None
    assert await jobs.enqueue(session, uid, "refit", None, dedupe_key="pair-1") is None
    await jobs.claim(session, "w")
    await jobs.finish(session, first)
    assert await jobs.enqueue(session, uid, "refit", None, dedupe_key="pair-1") is not None


async def test_defer_does_not_consume_attempt(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    await jobs.claim(session, "w")
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10)
    await jobs.defer(session, jid, until, "sin cuota")
    r = await _row(session, jid)
    assert r["status"] == "queued" and r["attempts"] == 0
    assert r["last_error"] == "sin cuota" and r["run_after"] == until
    assert r["locked_until"] is None and r["worker_id"] is None
    assert await jobs.claim(session, "w") == []


async def test_retry_only_dead_refit(session, regular_user):
    uid = regular_user.id
    refit = await jobs.enqueue(session, uid, "refit", None)
    shadow = (await _enqueue(session, uid, kind="shadow"))[0]
    await session.execute(text(
        "UPDATE decision_jobs SET status='dead', attempts=5, payload=NULL WHERE id IN (:a,:b)"),
        {"a": refit, "b": shadow})
    assert await jobs.retry(session, shadow) is False
    assert await jobs.retry(session, refit) is True
    r = await _row(session, refit)
    assert r["status"] == "queued" and r["attempts"] == 0
    assert (await _row(session, shadow))["status"] == "dead"
    assert await jobs.retry(session, refit) is False  # no longer dead


async def test_purge_closed_7_days(session, regular_user):
    ids = await _enqueue(session, regular_user.id, 5)
    old, recent, live, oldfail, olddead = ids
    q = "UPDATE decision_jobs SET status=:s, finished_at = now() - make_interval(days => :d) WHERE id=:i"
    await session.execute(text(q), {"s": "done", "d": 8, "i": old})
    await session.execute(text(q), {"s": "done", "d": 6, "i": recent})
    await session.execute(text(q), {"s": "failed", "d": 9, "i": oldfail})
    await session.execute(text(q), {"s": "dead", "d": 9, "i": olddead})
    assert await jobs.purge_closed(session) == 3
    left = {r[0] for r in (await session.execute(text("SELECT id FROM decision_jobs"))).all()}
    assert left == {recent, live}


async def test_stats(session, regular_user):
    assert await jobs.stats(session, regular_user.id) == {
        "queued": 0, "running": 0, "dead": 0, "oldest_queued_age_s": 0}
    ids = await _enqueue(session, regular_user.id, 3)
    await session.execute(text(
        "UPDATE decision_jobs SET run_after = now() - interval '100 seconds', "
        "created_at = now() - interval '100 seconds' WHERE id=:i"), {"i": ids[0]})
    await session.execute(text("UPDATE decision_jobs SET status='dead' WHERE id=:i"), {"i": ids[2]})
    await session.execute(text("UPDATE decision_jobs SET status='running' WHERE id=:i"), {"i": ids[1]})
    st = await jobs.stats(session, regular_user.id)
    assert (st["queued"], st["running"], st["dead"]) == (1, 1, 1)
    assert 99 <= st["oldest_queued_age_s"] <= 200
    assert await jobs.stats(session) == st


async def _batch(session, uid, total=1):
    return (await session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, :t) RETURNING id"),
        {"u": uid, "t": total})).scalar_one()


async def _expire(session, jid):
    await session.execute(text(
        "UPDATE decision_jobs SET locked_until = now() - interval '1 second' WHERE id=:i"), {"i": jid})


async def test_double_finish_counts_batch_once(session, regular_user):
    bid = await _batch(session, regular_user.id)
    [jid] = await _enqueue(session, regular_user.id, kind="batch_item", batch_id=bid)
    await jobs.claim(session, "w")
    await jobs.finish(session, jid, {"a": 1})
    await jobs.finish(session, jid, {"a": 2})
    assert (await _row(session, jid))["result"] == {"a": 1}
    assert (await session.execute(text("SELECT done FROM decision_batches WHERE id=:b"),
                                  {"b": bid})).scalar_one() == 1


async def test_fail_after_finish_does_not_requeue(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    [job] = await jobs.claim(session, "w")
    await jobs.finish(session, jid)
    await jobs.fail(session, job, "late")
    assert (await _row(session, jid))["status"] == "done"


async def test_stale_worker_cannot_touch_reclaimed_job(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    [j1] = await jobs.claim(session, "w1")
    await _expire(session, jid)
    [j2] = await jobs.claim(session, "w2")
    assert j2.id == jid
    await jobs.finish(session, jid, worker_id="w1")
    await jobs.fail(session, j1, "stale", worker_id="w1")
    await jobs.defer(session, jid, dt.datetime.now(dt.timezone.utc), "stale", worker_id="w1")
    r = await _row(session, jid)
    assert r["status"] == "running" and r["worker_id"] == "w2" and r["attempts"] == 2
    await jobs.finish(session, jid, worker_id="w2")
    assert (await _row(session, jid))["status"] == "done"


async def test_retry_blocked_by_live_dedupe_twin(session, regular_user):
    uid = regular_user.id
    old = await jobs.enqueue(session, uid, "refit", None, dedupe_key="pair-9")
    await session.execute(text("UPDATE decision_jobs SET status='dead' WHERE id=:i"), {"i": old})
    twin = await jobs.enqueue(session, uid, "refit", None, dedupe_key="pair-9")
    assert twin is not None
    assert await jobs.retry(session, old) is False
    assert (await _row(session, old))["status"] == "dead"


async def test_expired_lease_at_max_attempts_goes_dead(session, regular_user):
    bid = await _batch(session, regular_user.id)
    [jid] = await _enqueue(session, regular_user.id, kind="batch_item", batch_id=bid)
    await session.execute(text("UPDATE decision_jobs SET attempts=4 WHERE id=:i"), {"i": jid})
    await jobs.claim(session, "w1")  # attempts -> 5, then the worker dies
    await _expire(session, jid)
    assert await jobs.claim(session, "w2") == []
    r = await _row(session, jid)
    assert r["status"] == "dead" and r["payload"] is None and r["last_error"] == "lease expired"
    assert r["finished_at"] is not None
    assert (await session.execute(text("SELECT failed FROM decision_batches WHERE id=:b"),
                                  {"b": bid})).scalar_one() == 1


async def test_extend_lease(session, regular_user):
    [jid] = await _enqueue(session, regular_user.id)
    await jobs.claim(session, "w1")
    await session.execute(text(
        "UPDATE decision_jobs SET locked_until = now() + interval '5 seconds' WHERE id=:i"), {"i": jid})
    before = (await _row(session, jid))["locked_until"]
    assert await jobs.extend_lease(session, jid, "other") is False
    assert await jobs.extend_lease(session, jid, "w1") is True
    assert (await _row(session, jid))["locked_until"] > before
    await jobs.finish(session, jid)
    assert await jobs.extend_lease(session, jid, "w1") is False
