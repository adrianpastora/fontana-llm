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
# A deferral never pushes a job past this age (counted from ``created_at``): the job
# goes dead instead, so a job that can never run does not keep its payload forever.
# Long enough for one "next month" deferral of the paid cap.
MAX_DEFER_AGE = dt.timedelta(days=35)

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


_KILL_POISON = text("""
WITH dead AS (
    UPDATE decision_jobs SET status='dead', payload=NULL, finished_at=now(),
        last_error='lease expired', locked_until=NULL
    WHERE status='running' AND locked_until < now() AND attempts >= :max
    RETURNING batch_id
), cnt AS (
    SELECT batch_id, count(*) AS c FROM dead WHERE batch_id IS NOT NULL GROUP BY batch_id
)
UPDATE decision_batches b SET failed = b.failed + cnt.c FROM cnt WHERE b.id = cnt.batch_id
""")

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
    await session.execute(_KILL_POISON, {"max": MAX_ATTEMPTS})
    await session.execute(_REQUEUE_EXPIRED)
    rows = (await session.execute(
        _CLAIM, {"n": limit, "lease": LEASE_SECONDS, "w": worker_id})).all()
    rows = sorted(rows, key=lambda r: (r.run_after, r.id))
    return [Job(r.id, r.user_id, r.kind, r.payload, r.attempts, r.batch_id) for r in rows]


async def _bump_batch(session: AsyncSession, batch_id: Optional[int], column: str) -> None:
    assert column in ("done", "failed")
    if batch_id is not None:
        await session.execute(text(
            f"UPDATE decision_batches SET {column} = {column} + 1 WHERE id = :b"), {"b": batch_id})


def _guard(worker_id: Optional[str]) -> str:
    # Transitions only apply to a job that is still running (and, if given, still ours).
    return "status='running'" + (" AND worker_id = :w" if worker_id is not None else "")


async def finish(session: AsyncSession, job_id: int, result: Optional[dict] = None, *,
                 worker_id: Optional[str] = None) -> None:
    row = (await session.execute(text(f"""
        UPDATE decision_jobs SET status='done', payload=NULL, result=:r, finished_at=now(),
            locked_until=NULL
        WHERE id=:i AND {_guard(worker_id)}
        RETURNING batch_id
    """).bindparams(bindparam("r", type_=_JSON)), {"i": job_id, "r": result, "w": worker_id})).first()
    if row is not None:
        await _bump_batch(session, row.batch_id, "done")


async def fail(session: AsyncSession, job: Job, error: str, *,
               worker_id: Optional[str] = None) -> None:
    params = {"i": job.id, "e": error, "w": worker_id}
    if job.attempts >= MAX_ATTEMPTS:
        row = (await session.execute(text(f"""
            UPDATE decision_jobs SET status='dead', payload=NULL, last_error=:e,
                finished_at=now(), locked_until=NULL
            WHERE id=:i AND {_guard(worker_id)}
            RETURNING batch_id
        """), params)).first()
        if row is not None:
            await _bump_batch(session, row.batch_id, "failed")
        return
    await session.execute(text(f"""
        UPDATE decision_jobs SET status='queued', last_error=:e, locked_until=NULL, worker_id=NULL,
            run_after = now() + make_interval(secs => :s)
        WHERE id=:i AND {_guard(worker_id)}
    """), {**params, "s": backoff_seconds(job.attempts)})


async def kill(session: AsyncSession, job_id: int, reason: str, *,
               worker_id: Optional[str] = None) -> None:
    """Close a running job as dead now (it can never run); clears the payload."""
    row = (await session.execute(text(f"""
        UPDATE decision_jobs SET status='dead', payload=NULL, last_error=:e,
            finished_at=now(), locked_until=NULL
        WHERE id=:i AND {_guard(worker_id)}
        RETURNING batch_id
    """), {"i": job_id, "e": reason, "w": worker_id})).first()
    if row is not None:
        await _bump_batch(session, row.batch_id, "failed")


async def defer(session: AsyncSession, job_id: int, until: dt.datetime, reason: str, *,
                worker_id: Optional[str] = None) -> bool:
    """Back to the queue without spending an attempt (e.g. no quota right now).

    Returns False when ``until`` is past ``created_at + MAX_DEFER_AGE``: the job is
    closed dead instead (see ``kill``)."""
    res = await session.execute(text(f"""
        UPDATE decision_jobs SET status='queued', attempts = GREATEST(attempts - 1, 0),
            run_after=:u, last_error=:r, locked_until=NULL, worker_id=NULL
        WHERE id=:i AND {_guard(worker_id)}
          AND created_at + make_interval(secs => :age) >= :u
    """), {"i": job_id, "u": until, "r": reason, "w": worker_id,
           "age": MAX_DEFER_AGE.total_seconds()})
    if res.rowcount > 0:
        return True
    await kill(session, job_id, f"{reason} (aplazado demasiado tiempo)", worker_id=worker_id)
    return False


async def extend_lease(session: AsyncSession, job_id: int, worker_id: str) -> bool:
    res = await session.execute(text("""
        UPDATE decision_jobs SET locked_until = now() + make_interval(secs => :lease)
        WHERE id=:i AND status='running' AND worker_id=:w
    """), {"i": job_id, "w": worker_id, "lease": LEASE_SECONDS})
    return res.rowcount > 0


async def retry(session: AsyncSession, job_id: int) -> bool:
    """Dead -> queued. Only ``refit`` jobs: shadow/batch_item payloads are already gone."""
    res = await session.execute(text("""
        UPDATE decision_jobs SET status='queued', attempts=0, run_after=now(), finished_at=NULL,
            locked_until=NULL, worker_id=NULL
        WHERE id=:i AND status='dead' AND kind='refit'
          AND NOT EXISTS (
              SELECT 1 FROM decision_jobs o
              WHERE o.user_id = decision_jobs.user_id AND o.id <> decision_jobs.id
                AND o.dedupe_key IS NOT NULL AND o.dedupe_key = decision_jobs.dedupe_key
                AND o.status IN ('queued','running'))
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
