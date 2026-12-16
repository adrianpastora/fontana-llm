"""Shadow sampling and batch items (spec 5.6).

A fraction of real requests is replayed against the backup models of the
user's chain to collect calibration samples (the principal's answer vs. the
backup's answer to the same question).

Job semantics worth knowing:

* One ``shadow`` job covers every selected backup of one request. Candidates
  run in order. When one cannot run right now (no shadow quota), the samples
  gathered so far are stored, the finished candidates are removed from the
  payload, and the job is deferred. The next run therefore only repeats the
  pending candidates. ``attempts`` is not spent by a deferral. The final
  ``result`` only counts the last run.
* Paid routes (spec 5.8): a candidate whose route is paid is only sampled while
  the monthly paid cap leaves room and the route has a price on file (an unpriced
  route would record a NULL cost the cap never sees). Otherwise that candidate is
  skipped (``"paid_cap"`` / ``"paid_unpriced"``) and the rest still run. With the
  cap at 0 such candidates are not even enqueued. A batch principal whose only
  route is paid is deferred to next month while the cap is reached, and closed
  dead when it can never run.
* A job is never deferred past ``jobs.MAX_DEFER_AGE`` after it was created: it
  goes dead instead (``jobs.defer``).
* The job lease is extended between candidates (a provider call can take up to
  its 60 s read timeout and the lease is 60 s).
* Shadow calls go through ``router_core.decide`` with an explicit principal (one
  keyed route) and ``strategy="decision_shadow"``: no fallback inside the call,
  questions are not re-registered, and the reservation uses the shadow functions.
* Nothing here keeps the client's ``state`` beyond ``decision_jobs.payload``, which
  ``jobs.finish`` / ``jobs.fail`` clear when the job closes.
"""
from __future__ import annotations

import datetime as dt
import random
from typing import Any, Callable, Optional

import httpx
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.decisions import jobs, maps_repo
from app.decisions import router_core
from app.decisions.fingerprint import fingerprint
from app.decisions.questions_repo import QuestionsRepository
from app.decisions.router_core import (
    AllCandidatesFailed, ChainEntry, DecisionOutcome, ShadowQuotaUnavailable,
)
from app.decisions.schema import (
    NORMALIZABLE_TYPES, DecisionRequest, FreeAIControls, Question,
)
from app.decisions.settings_repo import DecisionSettings, SettingsRepository
from app.logging_config import get_logger
from app.providers import catalog
from app.repositories.pricing_repo import PricingRepository

log = get_logger("freeai.decisions.shadow")

QUOTA_DEFER = dt.timedelta(minutes=15)
PAID_CAP_REASON = "tope de pago"
PAID_UNPRICED_REASON = "ruta de pago sin precio"
QUOTA_REASON = "sin cuota de sombra"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _next_month_start(now: dt.datetime) -> dt.datetime:
    now = now.astimezone(dt.timezone.utc)
    year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return dt.datetime(year, month, 1, tzinfo=dt.timezone.utc)


def _fingerprints(questions: dict[str, Question]) -> dict[str, str]:
    out: dict[str, str] = {}
    for qid, q in questions.items():
        if q.type not in NORMALIZABLE_TYPES:
            continue
        try:
            out[qid] = fingerprint(q)
        except Exception:  # noqa: BLE001 - not normalizable
            continue
    return out


def _principal_answered(outcome: DecisionOutcome, reference_model: str) -> bool:
    return (outcome.fallback_position == 0
            or router_core._short_model(outcome.model) == router_core._short_model(reference_model))


async def maybe_enqueue_shadow(
    session: AsyncSession, user_id: int, req: DecisionRequest, outcome: DecisionOutcome,
    settings: DecisionSettings, *, rng: Callable[[], float] = random.random,
) -> Optional[int]:
    """Enqueue a ``shadow`` job for the backups that need samples. Returns the job id."""
    chain = settings.chain
    if len(chain) < 2 or req.assets:
        return None
    reference = (outcome.response.freeai or {}).get("reference_model")
    if not reference or chain[0].model != reference or not _principal_answered(outcome, reference):
        return None
    fps = _fingerprints(req.questions)
    if not fps:
        return None

    repo = QuestionsRepository(session)
    picked: list[ChainEntry] = []
    seen: set[str] = set()
    keyed = None
    for entry in chain[1:]:
        if entry.model == reference or entry.model in seen:
            continue
        seen.add(entry.model)
        if settings.paid_calibration_cap_usd <= 0:
            # A candidate that could only run on a paid route never runs at cap 0.
            if keyed is None:
                keyed = await router_core._keyed_providers(session, user_id)
            routes = router_core.candidate_routes(entry, keyed)
            if routes and all(catalog.is_paid(*r) for r in routes):
                continue
        learning = False
        for fp in set(fps.values()):
            if await repo.count_samples(user_id, fp, reference, entry.model) < settings.shadow_target:
                learning = True
                break
        rate = settings.shadow_rate if learning else settings.shadow_maintenance_rate
        if rng() < rate:
            picked.append(entry)
    if not picked:
        return None

    payload = {
        "state": req.state,
        "questions": {qid: req.questions[qid].model_dump(mode="json", exclude_none=True) for qid in fps},
        "reference_model": reference,
        "ref_answers": {qid: outcome.response.answers[qid].model_dump(mode="json")
                        for qid in fps if qid in outcome.response.answers},
        "candidates": [{"model": e.model, "providers": e.providers} for e in picked],
    }
    return await jobs.enqueue(session, user_id, "shadow", payload)


async def month_paid_spend(session: AsyncSession, user_id: int) -> float:
    """``cost_usd`` of shadow/batch traffic in the current UTC calendar month."""
    now = _utcnow()
    start = dt.datetime(now.year, now.month, 1, tzinfo=dt.timezone.utc).timestamp()
    return float((await session.execute(text(
        "SELECT COALESCE(sum(cost_usd), 0) FROM usage_events "
        "WHERE user_id = :u AND strategy = 'decision_shadow' AND occurred_at >= :s"),
        {"u": user_id, "s": start})).scalar_one())


class LeaseLost(Exception):
    """The job's lease expired and another worker may own it: stop touching it."""


async def _hold_lease(session: AsyncSession, job: jobs.Job, worker_id: Optional[str]) -> None:
    if worker_id is not None and not await jobs.extend_lease(session, job.id, worker_id):
        raise LeaseLost(f"lease perdido en el trabajo {job.id}")


class _Deferred(Exception):
    def __init__(self, until: dt.datetime, reason: str):
        super().__init__(reason)
        self.until = until
        self.reason = reason


async def _calibration_routes(
    session: AsyncSession, user_id: int, settings: DecisionSettings,
    routes: list[tuple[str, str]],
) -> tuple[list[tuple[str, str]], Optional[str]]:
    """The routes (in order) calibration traffic may use, and why none if empty.

    Free routes always. A paid route only with a price on file (its cost must be
    counted against the cap) while this month's spend is below the cap. The
    reason is ``"paid_cap"`` or ``"paid_unpriced"`` when routes exist but none is
    allowed, else None."""
    paid = [r for r in routes if catalog.is_paid(*r)]
    if not paid:
        return list(routes), None
    pricing = PricingRepository(session)
    priced = {r for r in paid if await pricing.get(*r) is not None}
    open_ = (bool(priced) and settings.paid_calibration_cap_usd > 0
             and await month_paid_spend(session, user_id) < settings.paid_calibration_cap_usd)
    allowed = [r for r in routes if not catalog.is_paid(*r) or (open_ and r in priced)]
    if allowed or not routes:
        return allowed, None
    capped = priced or settings.paid_calibration_cap_usd <= 0
    return allowed, ("paid_cap" if capped else "paid_unpriced")


async def _store_payload(session: AsyncSession, job: jobs.Job, worker_id: Optional[str]) -> None:
    sql = "UPDATE decision_jobs SET payload = :p WHERE id = :i AND status = 'running'"
    params: dict[str, Any] = {"p": job.payload, "i": job.id}
    if worker_id is not None:
        sql += " AND worker_id = :w"
        params["w"] = worker_id
    await session.execute(text(sql).bindparams(bindparam("p", type_=JSONB(none_as_null=True))), params)


def _request_from(payload: dict) -> DecisionRequest:
    return DecisionRequest.model_validate({
        "state": payload["state"],
        "questions": payload["questions"],
    })


def _answers_dump(outcome: DecisionOutcome) -> dict[str, dict]:
    return {qid: a.model_dump(mode="json") for qid, a in outcome.response.answers.items()}


async def _run_candidates(
    session: AsyncSession, job: jobs.Job, *, client: httpx.AsyncClient, worker_id: Optional[str],
    source: str,
) -> dict:
    payload = job.payload or {}
    req = _request_from(payload)
    fps = _fingerprints(req.questions)
    reference = payload["reference_model"]
    ref_answers: dict[str, dict] = payload.get("ref_answers") or {}
    settings = await SettingsRepository(session).get(job.user_id)
    keyed = await router_core._keyed_providers(session, job.user_id)
    backups = {e.model: e for e in settings.chain[1:]}
    repo = QuestionsRepository(session)
    controls = FreeAIControls()

    samples = 0
    skipped: dict[str, str] = {}
    pending = list(payload.get("candidates") or [])
    deferred: Optional[_Deferred] = None

    for cand in list(pending):
        model = cand["model"]
        await _hold_lease(session, job, worker_id)
        entry = backups.get(model)
        routes = router_core.candidate_routes(entry, keyed) if entry else []
        allowed, blocked = await _calibration_routes(session, job.user_id, settings, routes)
        if blocked:
            skipped[model] = blocked
        elif not allowed:
            skipped[model] = "candidate_unavailable"
        else:
            provider, _route_model = allowed[0]
            try:
                outcome = await router_core.decide(
                    session, job.user_id, req.model_copy(update={"model": model}), controls,
                    client=client, strategy="decision_shadow",
                    principal=ChainEntry(model, [provider]),
                )
            except ShadowQuotaUnavailable:
                deferred = _Deferred(_utcnow() + QUOTA_DEFER, QUOTA_REASON)
                break
            except AllCandidatesFailed as exc:
                if exc.attempts and all(a.error_kind == "unsupported" for a in exc.attempts):
                    skipped[model] = "unsupported"
                else:
                    raise
            else:
                answers = _answers_dump(outcome)
                by_fp: dict[str, list[tuple[dict, dict]]] = {}
                for qid, fp in fps.items():
                    ref, got = ref_answers.get(qid), answers.get(qid)
                    if ref is None or got is None or ref.get("type") != got.get("type"):
                        continue
                    by_fp.setdefault(fp, []).append((ref, got))
                for fp, pairs in by_fp.items():
                    samples += await repo.add_samples(
                        job.user_id, fp, reference, model, pairs, source)
                    await maps_repo.maybe_schedule_refit(
                        session, job.user_id, fp, reference, model)
        pending.remove(cand)
        payload["candidates"] = pending
        job.payload = payload
        await _store_payload(session, job, worker_id)
        await session.commit()

    if deferred is not None:
        alive = await jobs.defer(session, job.id, deferred.until, deferred.reason,
                                 worker_id=worker_id)
        await session.commit()
        return {"deferred": deferred.until.isoformat(), "reason": deferred.reason,
                "samples": samples, "skipped": skipped, **({} if alive else {"dead": True})}
    return {"samples": samples, "skipped": skipped}


async def run_shadow_job(session: AsyncSession, job: jobs.Job, *, client: httpx.AsyncClient,
                         worker_id: Optional[str] = None) -> dict:
    """Returns ``{"samples", "skipped"}``; a deferral adds ``"deferred"`` (the job is
    already back in the queue and must not be finished)."""
    return await _run_candidates(session, job, client=client, worker_id=worker_id, source="shadow")


async def run_batch_item(session: AsyncSession, job: jobs.Job, *, client: httpx.AsyncClient,
                         worker_id: Optional[str] = None) -> dict:
    """Payload ``{state, questions[, candidates]}``. Calls the principal under shadow
    reservation, then samples the backups like a shadow job (``source="batch"``)."""
    payload = job.payload or {}
    settings = await SettingsRepository(session).get(job.user_id)
    chain = settings.chain or await router_core.effective_chain(session, job.user_id)
    if not chain:
        raise router_core.NoCandidates()
    principal = chain[0]
    if "candidates" not in payload:
        payload["candidates"] = [{"model": e.model, "providers": e.providers} for e in chain[1:]]
    if "ref_answers" not in payload:
        req = _request_from(payload)
        keyed = await router_core._keyed_providers(session, job.user_id)
        await _hold_lease(session, job, worker_id)
        # Gate on the routes the principal would actually use (free first), not on
        # every route the model has.
        routes = router_core.candidate_routes(principal, keyed)
        allowed, blocked = await _calibration_routes(session, job.user_id, settings, routes)
        until = None
        if blocked == "paid_cap" and settings.paid_calibration_cap_usd > 0:
            until, reason = _next_month_start(_utcnow()), PAID_CAP_REASON
        elif blocked:
            # Cap at 0 or no price on file: this item can never run.
            reason = PAID_UNPRICED_REASON if blocked == "paid_unpriced" else PAID_CAP_REASON
            await jobs.kill(session, job.id, reason, worker_id=worker_id)
            await session.commit()
            return {"dead": True, "reason": reason, "samples": 0, "skipped": {}}
        else:
            if allowed:
                providers = list(dict.fromkeys(p for p, _ in allowed))
                principal = ChainEntry(principal.model, providers)
            try:
                outcome = await router_core.decide(
                    session, job.user_id, req.model_copy(update={"model": principal.model}),
                    FreeAIControls(), client=client, strategy="decision_shadow",
                    principal=principal,
                )
            except ShadowQuotaUnavailable:
                until, reason = _utcnow() + QUOTA_DEFER, QUOTA_REASON
            else:
                # Batch questions are the user's own questions: register them like
                # real traffic does, or their refits find no question row.
                await router_core._register_questions(session, job.user_id, req, FreeAIControls())
                payload["reference_model"] = principal.model
                payload["ref_answers"] = _answers_dump(outcome)
                job.payload = payload
                await _store_payload(session, job, worker_id)
                await session.commit()
        if until is not None:
            alive = await jobs.defer(session, job.id, until, reason, worker_id=worker_id)
            await session.commit()
            return {"deferred": until.isoformat(), "reason": reason, "samples": 0, "skipped": {},
                    **({} if alive else {"dead": True})}
    job.payload = payload
    return await _run_candidates(session, job, client=client, worker_id=worker_id, source="batch")
