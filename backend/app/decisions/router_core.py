"""Decision router: pick who answers a System One request and call them.

The candidates are the routes of the principal model (routes to the same
canonical model replace each other without any calibration map, spec 5.4),
followed, for real traffic, by the routes of each backup model of the chain.
A backup answers only through an approved calibration map for every question
(or unconverted under ``fallback="any"``), spec 5.5-5.6.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.decisions import calibration
from app.decisions.capabilities import supports
from app.decisions.fingerprint import fingerprint
from app.decisions.maps_repo import MapsRepository
from app.decisions.questions_repo import QuestionsRepository
from app.decisions.settings_repo import SettingsRepository
from app.decisions.schema import (
    NORMALIZABLE_TYPES, DecisionRequest, DecisionResponse, FreeAIControls, Usage,
    is_normalizable, validate_answers,
)
from app.logging_config import get_logger
from app.metrics import (
    decision_conversions_total, decision_fallbacks_total, decision_requests_total,
)
from app.providers import build_decision_provider, catalog
from app.providers.base import ErrorKind, ProviderError, estimate_tokens, quarantine_seconds_for
from app.repositories import PricingRepository, RateRepository, UsageRepository
from app.repositories.budget_repo import BudgetRepository
from app.repositories.usage_repo import UsageEvent
from app.repositories.user_provider_repo import UserProviderRepository

log = get_logger("freeai.decisions")

FREEAI_ALIASES = ("", "freeai", "freeai-decide")
JEV_FALLBACK = "jev-1.14"
BUDGET_EXHAUSTED = "daily budget exhausted"


class UnknownModel(ValueError):
    """The ``model`` field names nothing we serve."""


class NoCandidates(Exception):
    """The automatic default has no model to use (spec 5.8: paid models never
    enter a chain on their own)."""


class ShadowQuotaUnavailable(Exception):
    """A ``decision_shadow`` call found no quota left for calibration traffic.
    Shadow calls never try the next route: the job is deferred instead."""

    def __init__(self, provider: str):
        super().__init__(f"no shadow quota on {provider}")
        self.provider = provider


class AllCandidatesFailed(Exception):
    def __init__(self, attempts: list["Attempt"]):
        super().__init__("no decision provider could answer")
        self.attempts = attempts


@dataclass
class ChainEntry:
    """``model`` is a canonical id. ``providers=None`` means "every free route
    the user has a key for" (or all keyed routes if the model has no free one)."""
    model: str
    providers: Optional[list[str]] = None


@dataclass
class Attempt:
    provider: str
    model: str
    error_kind: Optional[str]
    detail: str


@dataclass
class Candidate:
    """One route to call. ``maps`` (qid -> (fingerprint, MapVersion)) is set for a
    backup model whose answer can be converted; ``unapproved`` marks a backup
    served raw because ``fallback="any"`` let it in without a full set of maps."""
    provider: str
    route_model: str
    model: str
    backup: bool = False
    maps: Optional[dict] = None
    unapproved: bool = False


@dataclass
class DecisionOutcome:
    response: DecisionResponse
    provider: str
    model: str
    normalized: bool
    fallback_position: int
    attempts: list[Attempt] = field(default_factory=list)
    # A backup model answered. fallback_position can't tell: with no usable
    # route for the principal, the first backup is served at position 0.
    backup: bool = False


# ───────────── catalog helpers ─────────────

def _all_decision_models() -> list[tuple[str, str, str]]:
    """``(provider, route_model_id, canonical)`` in catalog order."""
    return [
        (name, m.id, m.canonical or m.id)
        for name, entry in catalog.CATALOG.items()
        for m in catalog.decision_models(name)
    ]


def known_canonicals() -> list[str]:
    seen: list[str] = []
    for _, _, canon in _all_decision_models():
        if canon not in seen:
            seen.append(canon)
    return seen


async def _keyed_providers(session: AsyncSession, user_id: int) -> dict:
    return {
        d.provider_name: d
        for d in await UserProviderRepository(session).list_for_user(user_id)
        if d.api_key and d.enabled
    }


async def default_chain(session: AsyncSession, user_id: int) -> list[ChainEntry]:
    """First catalog decision model the user has a keyed route for."""
    keyed = await _keyed_providers(session, user_id)
    for canon in known_canonicals():
        # Automatic choice: only models with a keyed free route that carries
        # no data-use notice (trains on / logs what you send). Paid-only
        # models and noticed routes are used when the user picks them
        # explicitly, never by default.
        if any(not catalog.is_paid(*r) and catalog.data_use_for(*r) is None
               for r in candidate_routes(ChainEntry(canon), keyed)):
            return [ChainEntry(canon)]
    return []


async def effective_chain(session: AsyncSession, user_id: int) -> list[ChainEntry]:
    """The user's configured chain, or the automatic default when empty."""
    chain = (await SettingsRepository(session).get(user_id)).chain
    return chain or await default_chain(session, user_id)


def resolve_principal(model_field: Optional[str], chain: list[ChainEntry]) -> ChainEntry:
    m = (model_field or "").strip()
    if m in FREEAI_ALIASES:
        if not chain:
            raise NoCandidates()
        return chain[0]
    if m == "jev-latest":
        return next((e for e in chain if e.model.startswith("jev-")), ChainEntry(JEV_FALLBACK))
    # An exact route id (e.g. the OpenRouter route "typesafe/jev-1.14").
    for provider, route_id, canon in _all_decision_models():
        if route_id == m and route_id != canon:
            # Naming a model by an aggregator's route id does not pin the
            # aggregator: the entry stays free-first (spec 5.8). Pinning takes
            # "openrouter/<route id>" or providers=["openrouter"].
            return ChainEntry(canon)
    if m in known_canonicals():
        return ChainEntry(m)
    # "<provider>/<model>" with a direct decision provider.
    if "/" in m:
        prefix, _, rest = m.partition("/")
        for provider, route_id, canon in _all_decision_models():
            if provider == prefix and rest in (route_id, canon):
                return ChainEntry(canon, [provider])
    raise UnknownModel(f"unknown model: {m}")


def candidate_routes(entry: ChainEntry, keyed: dict) -> list[tuple[str, str]]:
    """Routes to call, in order. A paid route only enters when named in
    ``entry.providers``, or when the model has no free route at all in the
    catalog (the user chose a paid-only model)."""
    all_routes = catalog.decision_routes(entry.model)
    routes = [r for r in all_routes if r[0] in keyed]
    if entry.providers is not None:
        return [r for r in routes if r[0] in entry.providers]
    if any(not catalog.is_paid(*r) for r in all_routes):
        return [r for r in routes if not catalog.is_paid(*r)]
    return routes


# ───────────── estimation and cost ─────────────

def estimate_input_tokens(req: DecisionRequest) -> int:
    instr = " ".join(str(q.instructions) for q in req.questions.values() if q.instructions)
    return max(1, estimate_tokens(json.dumps(req.state) + instr))


def _units(tokens: int, per_million: Optional[int]) -> int:
    if not per_million:
        return 0
    return max(1, math.ceil(tokens * per_million / 1_000_000))


def _route_spec(provider: str, model_id: str):
    return next((m.decision for m in catalog.decision_models(provider) if m.id == model_id), None)


def _quarantine(err: ProviderError) -> Optional[float]:
    q = quarantine_seconds_for(err)
    if err.kind == ErrorKind.SERVER_ERROR:
        return 60
    if err.kind == ErrorKind.NETWORK:
        return 30
    return q


def _short_model(model: str) -> str:
    return model.rsplit("/", 1)[-1]


async def _register_questions(
    session: AsyncSession, user_id: int, req: DecisionRequest, controls: FreeAIControls,
) -> None:
    """Record each normalizable question. Never breaks the answer."""
    try:
        repo = QuestionsRepository(session)
        for qid, q in req.questions.items():
            if q.type not in NORMALIZABLE_TYPES:
                continue
            try:
                fp = fingerprint(q)
            except Exception:  # noqa: BLE001 - not normalizable
                continue
            await repo.touch(user_id, fp, q, qid, controls.profile)
        await session.commit()
    except Exception:  # noqa: BLE001
        log.warning("decision question registry failed", exc_info=True)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass


async def _enqueue_shadow(
    session: AsyncSession, user_id: int, req: DecisionRequest, outcome: DecisionOutcome,
) -> None:
    """Shadow sampling after a good answer. Never breaks the response."""
    try:
        from app.decisions.shadow import maybe_enqueue_shadow  # shadow imports this module
        settings = await SettingsRepository(session).get(user_id)
        if await maybe_enqueue_shadow(session, user_id, req, outcome, settings) is not None:
            await session.commit()
    except Exception:  # noqa: BLE001
        log.warning("decision shadow enqueue failed", exc_info=True)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass


async def _candidates(
    session: AsyncSession, user_id: int, req: DecisionRequest, controls: FreeAIControls,
    principal: ChainEntry, keyed: dict, strategy: str, chain: Optional[list[ChainEntry]],
):
    """Yield ``(position, Candidate)``: the principal's routes, then, only once those
    are exhausted and one backup at a time, the routes of each backup of the chain.
    The position counts every route yielded before (backups without usable maps are
    never yielded)."""
    position = 0
    for p, m in candidate_routes(principal, keyed):
        yield position, Candidate(p, m, principal.model)
        position += 1
    if strategy != "decision" or controls.fallback == "none" or not is_normalizable(req):
        return
    try:
        fps = {qid: fingerprint(q) for qid, q in req.questions.items()}
    except Exception:  # noqa: BLE001 - not normalizable
        return
    if chain is None:
        chain = await effective_chain(session, user_id)
    idx = next((i for i, e in enumerate(chain) if e.model == principal.model), -1)
    repo = MapsRepository(session)
    seen = {principal.model}
    for entry in chain[idx + 1:]:
        if entry.model in seen:
            continue
        seen.add(entry.model)
        routes = candidate_routes(entry, keyed)
        if not routes:
            continue
        found = await repo.active_maps(user_id, list(fps.values()), principal.model, entry.model)
        maps: Optional[dict] = None
        if all(fp in found for fp in fps.values()):
            maps = {qid: (fp, found[fp]) for qid, fp in fps.items()}
        elif controls.fallback != "any":
            continue
        for p, m in routes:
            yield position, Candidate(p, m, entry.model, True, maps, maps is None)
            position += 1


def _convert(req: DecisionRequest, answers: dict, maps: dict) -> dict:
    """Whole-response conversion with one backup's maps; raises ProviderError(PARSING)."""
    out: dict = {}
    for qid, q in req.questions.items():
        ans, entry = answers.get(qid), maps.get(qid)
        if ans is None or entry is None:
            raise ProviderError("decision", f"'{qid}': cannot be converted", kind=ErrorKind.PARSING)
        try:
            out[qid] = calibration.convert_answer(q.type, ans, entry[1].knots, q.criteria)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError("decision", f"'{qid}': conversion failed ({exc})",
                                kind=ErrorKind.PARSING) from exc
    return out


# ───────────── the loop ─────────────

async def decide(
    session: AsyncSession,
    user_id: int,
    req: DecisionRequest,
    controls: FreeAIControls,
    *,
    client: httpx.AsyncClient,
    strategy: str = "decision",
    principal: Optional[ChainEntry] = None,
    client_hash: Optional[str] = None,
) -> DecisionOutcome:
    """Raises ``AllCandidatesFailed`` or ``ProviderError`` (CLIENT_ERROR stops).

    ``strategy="decision_shadow"`` (shadow sampling and batches) reserves with the
    shadow functions, which keep room for real traffic, and raises
    ``ShadowQuotaUnavailable`` instead of moving on to the next route.
    """
    chain: Optional[list[ChainEntry]] = None
    if principal is None:
        chain = await effective_chain(session, user_id)
        principal = resolve_principal(req.model, chain)
    keyed = await _keyed_providers(session, user_id)
    failed_conversion: set[str] = set()  # backups whose conversion already failed

    rate_repo = RateRepository(session)
    budget_repo = BudgetRepository(session)
    usage_repo = UsageRepository(session)
    pricing_repo = PricingRepository(session)
    est_tokens = estimate_input_tokens(req)
    attempts: list[Attempt] = []
    shadow = strategy == "decision_shadow"
    dsettings = await SettingsRepository(session).get(user_id) if shadow else None

    def skip(provider: str, model: str, kind: Optional[str], detail: str, outcome: str) -> None:
        attempts.append(Attempt(provider, model, kind, detail))
        decision_requests_total.labels(provider=provider, model=principal.model, outcome=outcome).inc()

    async for position, cand in _candidates(
            session, user_id, req, controls, principal, keyed, strategy, chain):
        provider_name, route_model = cand.provider, cand.route_model
        if cand.model in failed_conversion:
            # Deterministic failure: another route of the same backup would only
            # waste (possibly paid) calls.
            skip(provider_name, route_model, "parsing",
                 "conversion failed on an earlier route of this model", "skipped_conversion")
            continue
        dto = keyed[provider_name]
        ok, reason = supports(provider_name, route_model, req)
        if not ok:
            skip(provider_name, route_model, "unsupported", reason or "not supported", "skipped_capability")
            continue
        provider = build_decision_provider(provider_name, dto.api_key, dto.default_model, dto.extra)
        if provider is None:
            skip(provider_name, route_model, "unsupported", "the provider does not support decisions",
                 "skipped_capability")
            continue

        if dsettings is not None:
            reservation = await rate_repo.try_reserve_shadow(
                user_id, provider_name, "decision", dto.rpm_limit, dto.rpd_limit,
                dsettings.shadow_max_share, dsettings.shadow_daily_cap,
            )
        else:
            reservation = await rate_repo.try_reserve(
                user_id, provider_name, dto.rpm_limit, dto.rpd_limit, kind="decision",
            )
        if reservation is None:
            await session.commit()
            if shadow:
                raise ShadowQuotaUnavailable(provider_name)
            skip(provider_name, route_model, "rate_limited",
                 "no quota available or quarantined", "skipped_quota")
            continue

        spec = _route_spec(provider_name, route_model)
        entry = catalog.get(provider_name)
        reserved_units = 0
        budget_day = dt.datetime.now(dt.timezone.utc).date()
        if entry and entry.daily_budget_units and spec and spec.units_per_million_input:
            units = _units(est_tokens, spec.units_per_million_input)
            if not await budget_repo.try_reserve(
                user_id, provider_name, units, entry.daily_budget_units,
                shadow=shadow, max_share=dsettings.shadow_max_share if dsettings else 1.0,
            ):
                await rate_repo.rollback(reservation)
                await session.commit()
                if shadow:
                    raise ShadowQuotaUnavailable(provider_name)
                skip(provider_name, route_model, "quota_exhausted", BUDGET_EXHAUSTED, "skipped_budget")
                continue
            reserved_units = units
        await session.commit()  # make the reservations visible to concurrent requests

        started = time.time()
        settled = False
        try:
            try:
                result = await provider.decide(req, route_model, client)
                answers = validate_answers(req, result.answers)
                raw_answers = None
                if cand.maps is not None and controls.normalize:
                    raw_answers = answers
                    try:
                        answers = _convert(req, answers, cand.maps)
                    except ProviderError:
                        failed_conversion.add(cand.model)
                        raise
            except ProviderError as err:
                latency_ms = int((time.time() - started) * 1000)
                await rate_repo.commit(
                    reservation, latency_ms, ok=False, error=err.message,
                    error_kind=err.kind.value, quarantine_seconds=_quarantine(err),
                )
                if reserved_units:
                    await budget_repo.adjust(user_id, provider_name, budget_day, -reserved_units, shadow=shadow)
                await usage_repo.record(UsageEvent(
                    provider=provider_name, model=route_model, strategy=strategy,
                    outcome=err.kind.value, latency_ms=latency_ms, client_hash=client_hash,
                    user_id=user_id, fallback_position=position,
                    budget_units=reserved_units or None,
                ))
                await session.commit()
                settled = True
                attempts.append(Attempt(provider_name, route_model, err.kind.value, err.message[:200]))
                decision_requests_total.labels(
                    provider=provider_name, model=principal.model, outcome=err.kind.value).inc()
                if err.kind == ErrorKind.CLIENT_ERROR:
                    raise
                continue
            latency_ms = int((time.time() - started) * 1000)
            in_tok, out_tok = result.usage_input_tokens, result.usage_output_tokens
            real_units = _units(in_tok, spec.units_per_million_input) if reserved_units and spec else 0
            await rate_repo.commit(
                reservation, latency_ms, ok=True, prompt_tokens=in_tok, completion_tokens=out_tok,
            )
            if reserved_units and real_units != reserved_units:
                await budget_repo.adjust(
                    user_id, provider_name, budget_day, real_units - reserved_units, shadow=shadow)
            cost: Optional[float] = 0.0
            if catalog.is_paid(provider_name, route_model):
                cost = await pricing_repo.compute_cost_usd(provider_name, route_model, in_tok, out_tok)
            await usage_repo.record(UsageEvent(
                provider=provider_name, model=route_model, strategy=strategy, outcome="success",
                latency_ms=latency_ms, prompt_tokens=in_tok, completion_tokens=out_tok,
                client_hash=client_hash, user_id=user_id, fallback_position=position,
                cost_usd=cost, budget_units=real_units or None,
            ))
            await session.commit()
            settled = True
        finally:
            if not settled:
                # Cancelled or unexpected exception (also one raised while recording
                # the outcome): drop the unsaved writes, then release what was reserved.
                try:
                    await session.rollback()
                    await rate_repo.rollback(reservation)
                    if reserved_units:
                        await budget_repo.adjust(user_id, provider_name, budget_day, -reserved_units, shadow=shadow)
                    await session.commit()
                except Exception:  # noqa: BLE001
                    log.warning("decision reservation rollback failed",
                                provider=provider_name, exc_info=True)

        decision_requests_total.labels(
            provider=provider_name, model=principal.model, outcome="success").inc()

        if strategy == "decision":  # shadow/batch traffic is not real usage
            await _register_questions(session, user_id, req, controls)

        converted = raw_answers is not None
        freeai: dict = {
            "provider": provider_name,
            "reference_model": principal.model,
            "normalized": converted,
            "fallback_position": position,
            "maps": ({qid: {"version": mv.version, "fingerprint": fp}
                      for qid, (fp, mv) in cand.maps.items()} if converted else {}),
            "raw_answers": raw_answers,
        }
        if cand.unapproved:
            freeai["unapproved"] = True
        if cand.backup:
            decision_fallbacks_total.labels(
                reference_model=principal.model, candidate_model=cand.model).inc()
        if converted:
            decision_conversions_total.inc(len(answers))
        response = DecisionResponse(
            model=_short_model(result.model or route_model),
            answers=answers,
            usage=Usage(input_tokens=in_tok, output_tokens=out_tok),
            freeai=freeai,
        )
        outcome = DecisionOutcome(
            response=response, provider=provider_name, model=response.model,
            normalized=converted, fallback_position=position, attempts=attempts,
            backup=cand.backup,
        )
        if strategy == "decision":
            await _enqueue_shadow(session, user_id, req, outcome)
        return outcome

    raise AllCandidatesFailed(attempts)
