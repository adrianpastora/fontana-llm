"""Panel-side decision provider tools: ``/api/decisions/*`` (panel auth)."""
from __future__ import annotations

import json
import random
import time
from dataclasses import fields as dc_fields
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import CurrentUser
from ..db import get_session
from ..decisions import calibration
from ..decisions import fingerprint as fpmod
from ..decisions import jobs, router_core
from ..decisions.maps_repo import GateNotMet, MapsRepository
from ..decisions.questions_repo import QuestionsRepository
from ..decisions.settings_repo import DecisionSettings, MalformedChain, SettingsRepository
from ..decisions.schema import DecisionRequest, FreeAIControls
from ..providers import ProviderError, catalog
from ..repositories.budget_repo import BudgetRepository
from ..repositories.user_provider_repo import UserProviderRepository
from ..security import get_current_user

router = APIRouter(prefix="/api/decisions", tags=["decisions-admin"])


def _failure(kind: str, message: str) -> dict:
    return {"ok": False, "error_kind": kind, "message": message}


@router.post("/providers/{name}/test")
async def test_provider(
    name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    """One minimal real ``noul`` call with the provider's default model and
    the user's own key. Provider failures are reported as ``ok: false``."""
    models = catalog.decision_models(name)
    dto = await UserProviderRepository(session).get(user.id, name)
    if not models or dto is None or not dto.api_key:
        raise HTTPException(status_code=404, detail="proveedor sin clave configurada")

    default = next((m for m in models if m.id == dto.default_model), models[0])
    # Pin the principal to this provider so the paid rule never blocks a
    # paid-only one.
    principal = router_core.ChainEntry(catalog.canonical_model(name, default.id), [name])
    req = DecisionRequest.model_validate({
        "model": principal.model,
        "state": "FreeAI test",
        "questions": {"q": {"type": "noul", "instructions": "¿Es una prueba?"}},
    })

    started = time.time()
    try:
        outcome = await router_core.decide(
            session, user.id, req, FreeAIControls(),
            client=request.app.state.orchestrator.http_client,
            # Not real traffic: no question registry, no shadow job.
            strategy="decision_test", principal=principal,
        )
    except router_core.AllCandidatesFailed as exc:
        first = exc.attempts[0] if exc.attempts else None
        return _failure((first.error_kind if first else None) or "unavailable",
                        first.detail if first else "ningún proveedor pudo contestar")
    except router_core.NoCandidates:
        return _failure("unavailable", "ningún proveedor pudo contestar")
    except ProviderError as exc:
        return _failure(exc.kind.value, exc.message)

    return {
        "ok": True,
        "model": outcome.model,
        "latency_ms": int((time.time() - started) * 1000),
        "message": f"clave válida, modelo {outcome.model} responde",
    }


# ───────────── settings ─────────────

_SCALAR_FIELDS = [f.name for f in dc_fields(DecisionSettings) if f.name not in ("chain", "updated_at")]
_UNIT_FIELDS = ("shadow_rate", "shadow_max_share", "shadow_maintenance_rate",
                "approve_min_rank_corr", "approve_min_agreement", "max_agreement_drop")
_MIN_FIELDS = {"paid_calibration_cap_usd": 0, "shadow_daily_cap": 0,
               "shadow_target": 1, "approve_min_n": 1}
MAX_BATCH_LINES = 1000
MAX_BATCH_BYTES = 5 * 1024 * 1024
MAX_POINTS = 300
BATCHABLE_TYPES = ("noul", "choice", "score")


class ChainEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    providers: Optional[list[str]] = None


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chain: Optional[list[ChainEntryIn]] = None
    confirm_principal_change: bool = False
    shadow_rate: Optional[float] = None
    shadow_target: Optional[int] = None
    shadow_maintenance_rate: Optional[float] = None
    shadow_max_share: Optional[float] = None
    shadow_daily_cap: Optional[int] = None
    approve_min_n: Optional[int] = None
    approve_min_rank_corr: Optional[float] = None
    approve_min_agreement: Optional[float] = None
    max_agreement_drop: Optional[float] = None
    paid_calibration_cap_usd: Optional[float] = None


def _chain_json(chain: list) -> list[dict]:
    return [{"model": e.model, "providers": e.providers} for e in chain]


def _route_view(provider: str, model_id: str, keyed: dict) -> dict:
    cm = catalog._find_model(provider, model_id)
    return {
        "provider": provider,
        "model_id": model_id,
        "keyed": provider in keyed,
        "paid": catalog.is_paid(provider, model_id),
        # USD per million input tokens (None = no price on file).
        "price": cm.price[0] if cm is not None and cm.price else None,
    }


def _routes_view(keyed: dict) -> list[dict]:
    out = []
    for canon in router_core.known_canonicals():
        routes = [_route_view(p, m, keyed) for p, m in catalog.decision_routes(canon)]
        out.append({"model": canon, "keyed": any(r["keyed"] for r in routes), "routes": routes})
    return out


async def _usage_view(session: AsyncSession, user_id: int, keyed: dict) -> dict:
    """Today's quota per keyed decision provider: real vs shadow requests
    (the same rolling 24 h window the reservation uses) and budget units."""
    rows = (await session.execute(text(
        "SELECT provider_name, COUNT(*) FILTER (WHERE shadow) AS shadow, "
        "COUNT(*) FILTER (WHERE NOT shadow) AS real FROM rate_events "
        "WHERE user_id = :u AND kind = 'decision' "
        "AND occurred_at >= EXTRACT(EPOCH FROM NOW()) - 86400 GROUP BY provider_name"),
        {"u": user_id})).mappings().all()
    counts = {r["provider_name"]: r for r in rows}
    budget = BudgetRepository(session)
    out: dict[str, dict] = {}
    for name, dto in keyed.items():
        if not catalog.decision_models(name):
            continue
        c = counts.get(name)
        entry = catalog.get(name)
        units, shadow_units = await budget.used_today(user_id, name)
        out[name] = {
            "requests": int(c["real"]) if c else 0,
            "shadow": int(c["shadow"]) if c else 0,
            "rpd": dto.rpd_limit,
            "units": units, "shadow_units": shadow_units,
            "budget": entry.daily_budget_units if entry else None,
        }
    return out


async def _principal(session: AsyncSession, user_id: int) -> Optional[str]:
    chain = await router_core.effective_chain(session, user_id)
    return chain[0].model if chain else None


@router.get("/settings")
async def get_settings(
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    s = await SettingsRepository(session).get(user.id)
    chain = await router_core.effective_chain(session, user.id)
    keyed = await router_core._keyed_providers(session, user.id)
    out: dict[str, Any] = {name: getattr(s, name) for name in _SCALAR_FIELDS}
    out["chain"] = _chain_json(chain)
    out["chain_is_default"] = not s.chain
    out["updated_at"] = s.updated_at
    out["routes"] = _routes_view(keyed)
    out["usage"] = await _usage_view(session, user.id, keyed)
    return out


async def _approvals_lost(session: AsyncSession, user_id: int, principal: str) -> int:
    return int((await session.execute(text(
        "SELECT count(*) FROM decision_approvals WHERE user_id = :u "
        "AND state = 'approved' AND reference_model = :ref"),
        {"u": user_id, "ref": principal})).scalar_one())


@router.put("/settings")
async def put_settings(
    body: SettingsIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    changes = body.model_dump(exclude={"chain", "confirm_principal_change"}, exclude_none=True)
    for name in _UNIT_FIELDS:
        if name in changes and not 0 <= changes[name] <= 1:
            raise HTTPException(status_code=400, detail=f"{name} debe estar entre 0 y 1")
    for name, low in _MIN_FIELDS.items():
        if name in changes and changes[name] < low:
            raise HTTPException(status_code=400, detail=f"{name} debe ser al menos {low}")

    if body.chain is not None:
        keyed = await router_core._keyed_providers(session, user.id)
        known = router_core.known_canonicals()
        seen: set[str] = set()
        chain = []
        for e in body.chain:
            if e.model not in known:
                raise HTTPException(status_code=400, detail=f"modelo desconocido: {e.model}")
            if e.model in seen:
                raise HTTPException(status_code=400, detail=f"modelo repetido en la cadena: {e.model}")
            seen.add(e.model)
            entry = router_core.ChainEntry(e.model, e.providers)
            if not router_core.candidate_routes(entry, keyed):
                raise HTTPException(
                    status_code=400,
                    detail=f"el modelo {e.model} no tiene ninguna ruta con clave configurada")
            chain.append(entry)

        try:
            old = await _principal(session, user.id)
        except MalformedChain:  # a broken stored chain can be overwritten
            old = None
        new = chain[0].model if chain else None
        if chain == [] and old is not None:
            default = await router_core.default_chain(session, user.id)
            new = default[0].model if default else None
        if old is not None and new != old and not body.confirm_principal_change:
            lost = await _approvals_lost(session, user.id, old)
            raise HTTPException(status_code=409, detail={
                "message": "cambiar el modelo principal deja sin efecto las aprobaciones actuales "
                           "(las equivalencias se miden contra el principal)",
                "approvals_lost": lost,
            })
        changes["chain"] = chain

    if changes:
        await SettingsRepository(session).put(user.id, **changes)
    return await get_settings(session=session, user=user)


# ───────────── questions and pairs ─────────────

_Q_COLS = ("fingerprint, type, last_id, profile, instructions, criteria, cut_points, "
           "request_count, superseded_by")


async def _candidate_status(
    session: AsyncSession, user_id: int, fp: str, principal: str, candidate: str,
    settings: DecisionSettings,
) -> dict:
    maps, qrepo = MapsRepository(session), QuestionsRepository(session)
    n = await qrepo.count_samples(user_id, fp, principal, candidate)
    latest = await maps.latest(user_id, fp, principal, candidate)
    appr = await maps.approval(user_id, fp, principal, candidate)
    if appr is not None:
        status = {"approved": "aprobado", "suspended": "suspendido",
                  "revoked": "revocado"}.get(appr.state, "calibrando")
    elif n == 0:
        status = "sin_datos"
    elif n < settings.approve_min_n or latest is None:
        status = "calibrando"
    elif not calibration.meets_gates(latest.metrics, settings):
        status = "listo"
    else:
        status = "calibrando"
    return {
        "model": candidate, "status": status, "n": n,
        "version": latest.version if latest else None,
        "approved_version": appr.map_version if appr is not None and appr.state == "approved" else None,
        "metrics": latest.metrics if latest else None,
    }


async def _question_view(session: AsyncSession, user_id: int, row, principal: Optional[str],
                         candidates: list[str], settings: DecisionSettings,
                         detail: bool = False) -> dict:
    out = {
        "fingerprint": row["fingerprint"], "short": fpmod.short(row["fingerprint"]),
        "last_id": row["last_id"], "profile": row["profile"],
        "request_count": row["request_count"], "type": row["type"],
        "superseded_by": row["superseded_by"],
        "candidates": [
            await _candidate_status(session, user_id, row["fingerprint"], principal, c, settings)
            for c in candidates
        ] if principal else [],
    }
    if detail:
        out["instructions"] = row["instructions"]
        out["criteria"] = row["criteria"]
        out["cut_points"] = row["cut_points"]
    return out


async def _question_context(session: AsyncSession, user_id: int):
    chain = await router_core.effective_chain(session, user_id)
    principal = chain[0].model if chain else None
    return principal, [e.model for e in chain[1:]], await SettingsRepository(session).get(user_id)


async def _get_question(session: AsyncSession, user_id: int, fp: str):
    row = (await session.execute(text(
        f"SELECT {_Q_COLS} FROM decision_questions WHERE user_id = :u AND fingerprint = :fp"),
        {"u": user_id, "fp": fp})).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="pregunta desconocida")
    return row


@router.get("/questions")
async def list_questions(
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict]:
    principal, cands, settings = await _question_context(session, user.id)
    rows = (await session.execute(text(
        f"SELECT {_Q_COLS} FROM decision_questions WHERE user_id = :u "
        "ORDER BY last_seen DESC, fingerprint LIMIT 500"), {"u": user.id})).mappings().all()
    return [await _question_view(session, user.id, r, principal, cands, settings) for r in rows]


@router.get("/questions/{fp}")
async def get_question(
    fp: str,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    row = await _get_question(session, user.id, fp)
    principal, cands, settings = await _question_context(session, user.id)
    return await _question_view(session, user.id, row, principal, cands, settings, detail=True)


class CutPointsIn(BaseModel):
    cut_points: list[float]


@router.put("/questions/{fp}/cut-points")
async def put_cut_points(
    fp: str, body: CutPointsIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    await _get_question(session, user.id, fp)
    cuts = body.cut_points
    if not cuts or any(not 0 < c < 1 for c in cuts):
        raise HTTPException(status_code=400,
                            detail="los cortes deben ser uno o más valores entre 0 y 1 (exclusivos)")
    cuts = sorted(set(cuts))
    await session.execute(
        text("UPDATE decision_questions SET cut_points = :c WHERE user_id = :u AND fingerprint = :fp"
             ).bindparams(bindparam("c", type_=JSONB)),
        {"c": cuts, "u": user.id, "fp": fp})
    return {"cut_points": cuts}


async def _pair_context(session: AsyncSession, user_id: int, fp: str,
                        candidate: str) -> tuple[Any, str]:
    """The question and the principal; ``404`` unless ``candidate`` is a backup of
    the effective chain or the pair already has data (samples, maps or approval)."""
    q = await _get_question(session, user_id, fp)
    chain = await router_core.effective_chain(session, user_id)
    if not chain:
        raise HTTPException(status_code=404, detail="no hay modelo principal configurado")
    principal = chain[0].model
    if candidate not in {e.model for e in chain[1:]}:
        has_data = (await session.execute(text(
            "SELECT EXISTS (SELECT 1 FROM decision_samples WHERE user_id = :u AND fingerprint = :fp "
            "AND reference_model = :ref AND candidate_model = :c) "
            "OR EXISTS (SELECT 1 FROM decision_maps WHERE user_id = :u AND fingerprint = :fp "
            "AND reference_model = :ref AND candidate_model = :c) "
            "OR EXISTS (SELECT 1 FROM decision_approvals WHERE user_id = :u AND fingerprint = :fp "
            "AND reference_model = :ref AND candidate_model = :c)"),
            {"u": user_id, "fp": fp, "ref": principal, "c": candidate})).scalar_one()
        if not has_data:
            raise HTTPException(status_code=404, detail="pareja desconocida")
    return q, principal


def _points(qtype: str, rows) -> list[dict]:
    pts: list[dict] = []
    for r in rows:
        ref, cand = r["ref_answer"], r["cand_answer"]
        if qtype == "noul":
            x, y = cand.get("noul"), ref.get("noul")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                pts.append({"key": "_", "x": x, "y": y})
            continue
        cp, rp = cand.get("probabilities") or {}, ref.get("probabilities") or {}
        for k in sorted(cp.keys() & rp.keys()):
            if isinstance(cp[k], (int, float)) and isinstance(rp[k], (int, float)):
                pts.append({"key": k, "x": cp[k], "y": rp[k]})
    if len(pts) > MAX_POINTS:
        pts = random.sample(pts, MAX_POINTS)
    return pts


def _approval_view(a) -> Optional[dict]:
    if a is None:
        return None
    return {"state": a.state, "map_version": a.map_version, "reason": a.reason,
            "updated_by": a.updated_by, "updated_at": a.updated_at}


@router.get("/pairs/{fp}/{candidate}")
async def get_pair(
    fp: str, candidate: str,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    q, principal = await _pair_context(session, user.id, fp, candidate)
    maps = MapsRepository(session)
    versions = await maps.versions(user.id, fp, principal, candidate)
    settings = await SettingsRepository(session).get(user.id)
    rows = (await session.execute(text(
        "SELECT ref_answer, cand_answer FROM decision_samples WHERE user_id = :u "
        "AND fingerprint = :fp AND reference_model = :ref AND candidate_model = :cand "
        "AND holdout = false ORDER BY random() LIMIT :lim"),
        {"u": user.id, "fp": fp, "ref": principal, "cand": candidate,
         "lim": MAX_POINTS})).mappings().all()
    return {
        "reference_model": principal,
        "versions": [{"version": v.version, "n_samples": v.n_samples, "metrics": v.metrics,
                      "created_at": v.created_at} for v in versions],
        "approval": _approval_view(await maps.approval(user.id, fp, principal, candidate)),
        "knots": versions[-1].knots if versions else None,
        # Why the latest version cannot be approved yet (empty = it can).
        "gate_reasons": (calibration.meets_gates(versions[-1].metrics, settings)
                         if versions else ["no hay versiones del mapa"]),
        "points": _points(q["type"], rows),
    }


class ApproveIn(BaseModel):
    version: Optional[int] = None


class ReasonIn(BaseModel):
    reason: str


@router.post("/pairs/{fp}/{candidate}/approve")
async def approve_pair(
    fp: str, candidate: str, body: ApproveIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _, principal = await _pair_context(session, user.id, fp, candidate)
    settings = await SettingsRepository(session).get(user.id)
    try:
        a = await MapsRepository(session).approve(
            user.id, fp, principal, candidate, body.version, user.username, settings)
    except GateNotMet as exc:
        raise HTTPException(status_code=409, detail={
            "message": "no se cumplen los requisitos para aprobar", "reasons": exc.reasons})
    return _approval_view(a)


@router.post("/pairs/{fp}/{candidate}/suspend")
async def suspend_pair(
    fp: str, candidate: str, body: ReasonIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _, principal = await _pair_context(session, user.id, fp, candidate)
    return _approval_view(await MapsRepository(session).suspend(
        user.id, fp, principal, candidate, body.reason, user.username))


@router.post("/pairs/{fp}/{candidate}/revoke")
async def revoke_pair(
    fp: str, candidate: str, body: ReasonIn,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    _, principal = await _pair_context(session, user.id, fp, candidate)
    return _approval_view(await MapsRepository(session).revoke(
        user.id, fp, principal, candidate, body.reason, user.username))


@router.post("/pairs/{fp}/{candidate}/seed-from/{old_fp}")
async def seed_pair(
    fp: str, candidate: str, old_fp: str,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Copy the old pair's latest map as version 1 of the new one. It carries
    ``n_samples=0`` so it can never pass the approval gates, and no approval is written."""
    _, principal = await _pair_context(session, user.id, fp, candidate)
    await _get_question(session, user.id, old_fp)
    maps = MapsRepository(session)
    old = await maps.latest(user.id, old_fp, principal, candidate)
    if old is None:
        raise HTTPException(status_code=404, detail="la pareja anterior no tiene mapa que copiar")
    if await maps.latest(user.id, fp, principal, candidate) is not None:
        raise HTTPException(status_code=409, detail="la pareja nueva ya tiene versiones del mapa")
    mv = await maps.create(user.id, fp, principal, candidate, old.knots,
                           {"seeded_from": old_fp}, 0)
    return {"version": mv.version}


# ───────────── calibration batches and jobs ─────────────

def _bad_line(n: int, why: str) -> HTTPException:
    return HTTPException(status_code=400, detail=f"línea {n}: {why}")


def _parse_batch(body: bytes) -> list[dict]:
    try:
        raw = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="el lote debe estar en UTF-8")
    if raw.endswith("\n"):
        raw = raw[:-1]
    lines = raw.split("\n")
    if len(lines) > MAX_BATCH_LINES:
        raise HTTPException(status_code=400,
                            detail=f"el lote tiene {len(lines)} líneas; el máximo es {MAX_BATCH_LINES}")
    payloads = []
    for n, line in enumerate(lines, start=1):
        line = line.rstrip("\r")
        if not line.strip():
            raise _bad_line(n, "vacía")
        try:
            req = DecisionRequest.model_validate(json.loads(line))
        except json.JSONDecodeError:
            raise _bad_line(n, "no es JSON válido")
        except ValidationError as exc:
            err = exc.errors()[0]
            raise _bad_line(n, f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}")
        if not req.questions:
            raise _bad_line(n, "no tiene preguntas")
        if req.assets:
            raise _bad_line(n, "los lotes no admiten assets")
        bad = next((q.type for q in req.questions.values() if q.type not in BATCHABLE_TYPES), None)
        if bad is not None:
            raise _bad_line(n, f"tipo de pregunta no admitido en lotes: {bad}")
        payloads.append({
            "state": req.state,
            "questions": {k: q.model_dump(mode="json", exclude_none=True)
                          for k, q in req.questions.items()},
        })
    return payloads


async def _read_capped(request: Request, limit: int) -> bytes:
    """The request body, or ``413`` as soon as it exceeds ``limit`` bytes."""
    too_big = HTTPException(status_code=413, detail=f"el lote supera {limit // (1024 * 1024)} MB")
    try:
        if int(request.headers.get("content-length") or 0) > limit:
            raise too_big
    except ValueError:
        pass
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > limit:
            raise too_big
    return bytes(buf)


@router.post("/calibration/batches")
async def create_batch(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    payloads = _parse_batch(await _read_capped(request, MAX_BATCH_BYTES))
    batch_id = (await session.execute(text(
        "INSERT INTO decision_batches (user_id, total) VALUES (:u, :t) RETURNING id"),
        {"u": user.id, "t": len(payloads)})).scalar_one()
    for p in payloads:
        await jobs.enqueue(session, user.id, "batch_item", p, batch_id=batch_id)
    return {"id": batch_id, "total": len(payloads)}


@router.get("/calibration/batches/{batch_id}")
async def get_batch(
    batch_id: int,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    row = (await session.execute(text(
        "SELECT total, done, failed FROM decision_batches WHERE id = :b AND user_id = :u"),
        {"b": batch_id, "u": user.id})).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="lote desconocido")
    return {"total": row["total"], "done": row["done"], "failed": row["failed"],
            "queued": max(row["total"] - row["done"] - row["failed"], 0)}


@router.get("/jobs")
async def list_jobs(
    status: Optional[str] = None,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict]:
    rows = (await session.execute(text(
        "SELECT id, kind, status, attempts, last_error, created_at FROM decision_jobs "
        "WHERE user_id = :u AND (CAST(:s AS text) IS NULL OR status = :s) "
        "ORDER BY id DESC LIMIT 200"), {"u": user.id, "s": status})).mappings().all()
    return [dict(r) for r in rows]


@router.post("/jobs/{job_id}/retry")
async def retry_job(
    job_id: int,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    row = (await session.execute(text(
        "SELECT kind FROM decision_jobs WHERE id = :i AND user_id = :u"),
        {"i": job_id, "u": user.id})).first()
    if row is None:
        raise HTTPException(status_code=404, detail="trabajo desconocido")
    if row.kind != "refit":
        raise HTTPException(status_code=409,
                            detail="el estado ya se borró; vuelve a enviar el lote")
    if not await jobs.retry(session, job_id):
        raise HTTPException(status_code=409, detail="el trabajo no se puede reintentar ahora")
    return {"ok": True}
