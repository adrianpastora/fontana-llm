"""Postgres job queue: leases, exponential backoff and dead-letter (spec 5.6).

Commit contract: every function runs inside the caller's session/transaction and
commits nothing; the caller commits. ``claim`` does the requeue of expired leases,
the ``FOR UPDATE SKIP LOCKED`` selection and the status update in one transaction,
so two workers only exclude each other once the claiming transaction holds its row
locks; commit right after ``claim`` to publish the lease.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

MAX_ATTEMPTS = 5
LEASE_SECONDS = 60

_JSON = JSONB(none_as_null=True)


@dataclass
class Job:
    id: int
    user_id: int
    kind: str
    payload: Optional[dict]
    attempts: int
    batch_id: Optional[int]


def backoff_seconds(attempts: int) -> int:
    return min(30 * 2 ** (attempts - 1), 3600)


_ENQUEUE = text("""
INSERT INTO decision_jobs (user_id, kind, payload, dedupe_key, batch_id, run_after)
VALUES (:u, :kind, :payload, :dedupe, :batch, COALESCE(:run_after, now()))
ON CONFLICT DO NOTHING
RETURNING id
""").bindparams(bindparam("payload", type_=_JSON))


async def enqueue(session: AsyncSession, user_id: int, kind: str, payload: Optional[dict], *,
                  dedupe_key: Optional[str] = None, batch_id: Optional[int] = None,
                  run_after: Optional[dt.datetime] = None) -> Optional[int]:
    """Returns the new job id, or None if a live job with the same dedupe_key exists."""
    return (await session.execute(_ENQUEUE, {
        "u": user_id, "kind": kind, "payload": payload, "dedupe": dedupe_key,
        "batch": batch_id, "run_after": run_after,
    })).scalar_one_or_none()


_REQUEUE_EXPIRED = text("""
UPDATE decision_jobs SET status='queued', locked_until=NULL, worker_id=NULL
WHERE status='running' AND locked_until < now()
""")

_CLAIM = text("""
WITH picked AS (
    SELECT id FROM decision_jobs
    WHERE status='queued' AND run_after <= now()
    ORDER BY run_after
    FOR UPDATE SKIP LOCKED
    LIMIT :n
)
UPDATE decision_jobs j
SET status='running', attempts = j.attempts + 1,
    locked_until = now() + make_interval(secs => :lease), worker_id = :w
FROM picked
WHERE j.id = picked.id
RETURNING j.id, j.user_id, j.kind, j.payload, j.attempts, j.batch_id, j.run_after
""")


async def claim(session: AsyncSession, worker_id: str, limit: int = 10) -> list[Job]:
    await session.execute(_REQUEUE_EXPIRED)
    rows = (await session.execute(
        _CLAIM, {"n": limit, "lease": LEASE_SECONDS, "w": worker_id})).all()
    rows = sorted(rows, key=lambda r: (r.run_after, r.id))
    return [Job(r.id, r.user_id, r.kind, r.payload, r.attempts, r.batch_id) for r in rows]


async def _bump_batch(session: AsyncSession, job_id: int, column: str) -> None:
    assert column in ("done", "failed")
    await session.execute(text(
        f"UPDATE decision_batches SET {column} = {column} + 1 "
        "WHERE id = (SELECT batch_id FROM decision_jobs WHERE id = :i)"), {"i": job_id})


async def finish(session: AsyncSession, job_id: int, result: Optional[dict] = None) -> None:
    await session.execute(text("""
        UPDATE decision_jobs SET status='done', payload=NULL, result=:r, finished_at=now(),
            locked_until=NULL
        WHERE id=:i
    """).bindparams(bindparam("r", type_=_JSON)), {"i": job_id, "r": result})
    await _bump_batch(session, job_id, "done")


async def fail(session: AsyncSession, job: Job, error: str) -> None:
    if job.attempts >= MAX_ATTEMPTS:
        await session.execute(text("""
            UPDATE decision_jobs SET status='dead', payload=NULL, last_error=:e,
                finished_at=now(), locked_until=NULL
            WHERE id=:i
        """), {"i": job.id, "e": error})
        await _bump_batch(session, job.id, "failed")
        return
    await session.execute(text("""
        UPDATE decision_jobs SET status='queued', last_error=:e, locked_until=NULL, worker_id=NULL,
            run_after = now() + make_interval(secs => :s)
        WHERE id=:i
    """), {"i": job.id, "e": error, "s": backoff_seconds(job.attempts)})


async def defer(session: AsyncSession, job_id: int, until: dt.datetime, reason: str) -> None:
    """Back to the queue without spending an attempt (e.g. no quota right now)."""
    await session.execute(text("""
        UPDATE decision_jobs SET status='queued', attempts = GREATEST(attempts - 1, 0),
            run_after=:u, last_error=:r, locked_until=NULL, worker_id=NULL
        WHERE id=:i
    """), {"i": job_id, "u": until, "r": reason})


async def retry(session: AsyncSession, job_id: int) -> bool:
    """Dead -> queued. Only ``refit`` jobs: shadow/batch_item payloads are already gone."""
    res = await session.execute(text("""
        UPDATE decision_jobs SET status='queued', attempts=0, run_after=now(), finished_at=NULL,
            locked_until=NULL, worker_id=NULL
        WHERE id=:i AND status='dead' AND kind='refit'
    """), {"i": job_id})
    return res.rowcount > 0


async def purge_closed(session: AsyncSession, older_than_days: int = 7) -> int:
    res = await session.execute(text("""
        DELETE FROM decision_jobs
        WHERE status IN ('done','failed','dead')
          AND finished_at < now() - make_interval(days => :d)
    """), {"d": older_than_days})
    return res.rowcount


async def stats(session: AsyncSession, user_id: Optional[int] = None) -> dict[str, Any]:
    row = (await session.execute(text("""
        SELECT count(*) FILTER (WHERE status='queued') AS queued,
               count(*) FILTER (WHERE status='running') AS running,
               count(*) FILTER (WHERE status='dead') AS dead,
               COALESCE(EXTRACT(EPOCH FROM now() - min(run_after)
                        FILTER (WHERE status='queued' AND run_after <= now())), 0) AS age
        FROM decision_jobs
        WHERE (CAST(:u AS integer) IS NULL OR user_id = :u)
    """), {"u": user_id})).one()
    return {"queued": row.queued, "running": row.running, "dead": row.dead,
            "oldest_queued_age_s": int(row.age)}
