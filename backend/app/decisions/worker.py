"""Queue worker for decision jobs (spec 5.6). Runs inline in the API or standalone
(``python -m app.decisions.worker``).

One session per job, a commit after every transition. An exception in a job rolls
its session back and then fails the job in a fresh transaction (``jobs.fail``
applies the backoff / dead-letter rules).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any, Awaitable, Callable, Optional

import httpx

from app.decisions import jobs, maps_repo, shadow
from app.logging_config import get_logger
from app.metrics import (
    decision_jobs_dead, decision_jobs_queued, decision_oldest_job_age_seconds,
)

log = get_logger("freeai.decisions.worker")

REFIT_INTERVAL_S = 3600.0
_ERROR_MAX = 500

Handler = Callable[..., Awaitable[dict]]

async def _run_refit(session, job: jobs.Job, *, client: httpx.AsyncClient = None,
                     worker_id: Optional[str] = None) -> dict:
    return await maps_repo.run_refit(session, job)


HANDLERS: dict[str, Handler] = {
    "shadow": shadow.run_shadow_job,
    "batch_item": shadow.run_batch_item,
    "refit": _run_refit,
}


async def schedule_hourly_refits(sessionmaker) -> int:
    """Enqueue a refit for every pair with samples newer than its latest map version."""
    async with sessionmaker() as session:
        n = await maps_repo.schedule_hourly_refits(session)
        await session.commit()
    return n


async def refresh_job_gauges(sessionmaker) -> None:
    """Set the queue gauges from ``jobs.stats()``. Never raises."""
    if sessionmaker is None:
        return
    try:
        async with sessionmaker() as session:
            st = await jobs.stats(session)
        decision_jobs_queued.set(st["queued"])
        decision_jobs_dead.set(st["dead"])
        decision_oldest_job_age_seconds.set(st["oldest_queued_age_s"])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("decision_gauges_failed", error=str(exc))


async def _process(sessionmaker, job: jobs.Job, client: httpx.AsyncClient, worker_id: str) -> None:
    handler = HANDLERS.get(job.kind)
    try:
        async with sessionmaker() as session:
            # A claimed batch waits its turn: renew the lease before starting, and
            # abandon the job if it was lost (another worker may own it now).
            if not await jobs.extend_lease(session, job.id, worker_id):
                raise shadow.LeaseLost(f"lease perdido en el trabajo {job.id}")
            await session.commit()
            if handler is None:
                raise ValueError(f"tipo de trabajo desconocido: {job.kind}")
            result = await handler(session, job, client=client, worker_id=worker_id)
            r = result or {}
            # A deferral already requeued the job; a dead result already closed it.
            if not (r.get("deferred") or r.get("dead")):
                await jobs.finish(session, job.id, result, worker_id=worker_id)
            await session.commit()
    except asyncio.CancelledError:
        raise
    except shadow.LeaseLost as exc:
        log.warning("decision_job_abandoned", job_id=job.id, reason=str(exc))
    except Exception as exc:  # noqa: BLE001
        log.warning("decision_job_failed", job_id=job.id, kind=job.kind, error=str(exc))
        try:
            async with sessionmaker() as session:  # the failed session was rolled back on exit
                await jobs.fail(session, job, (str(exc) or type(exc).__name__)[:_ERROR_MAX],
                                worker_id=worker_id)
                await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc2:  # noqa: BLE001 - the lease expiry requeues the job
            log.error("decision_job_fail_failed", job_id=job.id, error=str(exc2))


async def _release(sessionmaker, pending: list[jobs.Job], worker_id: str) -> None:
    """Shutdown with claimed jobs left: hand them back without spending an attempt."""
    try:
        async with sessionmaker() as session:
            for job in pending:
                await jobs.defer(session, job.id, dt.datetime.now(dt.timezone.utc),
                                 "worker detenido", worker_id=worker_id)
            await session.commit()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - lease expiry requeues them
        log.error("decision_release_failed", error=str(exc))


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except asyncio.TimeoutError:
        pass


async def run_worker(sessionmaker, *, worker_id: str, batch_size: int = 10,
                     poll_seconds: float = 2.0, stop: asyncio.Event) -> None:
    last_refit = time.monotonic()
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        while not stop.is_set():
            try:
                async with sessionmaker() as session:
                    claimed = await jobs.claim(session, worker_id, batch_size)
                    await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.error("decision_worker_claim_failed", error=str(exc))
                await _sleep_or_stop(stop, poll_seconds)
                continue

            await refresh_job_gauges(sessionmaker)

            for i, job in enumerate(claimed):
                if stop.is_set():
                    await _release(sessionmaker, claimed[i:], worker_id)
                    break
                await _process(sessionmaker, job, client, worker_id)

            if time.monotonic() - last_refit >= REFIT_INTERVAL_S:
                last_refit = time.monotonic()
                try:
                    await schedule_hourly_refits(sessionmaker)
                except Exception as exc:  # noqa: BLE001
                    log.error("decision_refit_schedule_failed", error=str(exc))

            if not claimed:
                await _sleep_or_stop(stop, poll_seconds)


if __name__ == "__main__":  # python -m app.decisions.worker
    from app.decisions.__main__ import main
    main()
