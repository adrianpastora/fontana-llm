"""Versioned calibration maps, approvals and refits (spec 5.5, 5.7)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.decisions import calibration, jobs
from app.decisions.questions_repo import QuestionsRepository
from app.decisions.settings_repo import DecisionSettings, SettingsRepository

REFIT_MIN_NEW_SAMPLES = 50


class GateNotMet(Exception):
    def __init__(self, reasons: list[str]):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


@dataclass
class MapVersion:
    version: int
    knots: dict
    metrics: dict
    n_samples: int
    created_at: dt.datetime


@dataclass
class Approval:
    state: str
    map_version: int
    reason: Optional[str]
    updated_by: str
    updated_at: dt.datetime


_PAIR = ("user_id = :u AND fingerprint = :fp AND reference_model = :ref "
         "AND candidate_model = :cand")

_UPSERT_APPROVAL = text("""
INSERT INTO decision_approvals
    (user_id, fingerprint, reference_model, candidate_model, state, map_version, reason, updated_by)
VALUES (:u, :fp, :ref, :cand, :state, :ver, :reason, :by)
ON CONFLICT (user_id, fingerprint, reference_model, candidate_model) DO UPDATE SET
    state = EXCLUDED.state, map_version = EXCLUDED.map_version, reason = EXCLUDED.reason,
    updated_by = EXCLUDED.updated_by, updated_at = now()
""")


def _params(u: int, fp: str, ref: str, cand: str, **extra: Any) -> dict[str, Any]:
    return {"u": u, "fp": fp, "ref": ref, "cand": cand, **extra}


def _row(r) -> MapVersion:
    return MapVersion(r["version"], r["knots"], r["metrics"], r["n_samples"], r["created_at"])


class MapsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _select(self, u: int, fp: str, ref: str, cand: str, tail: str,
                      **extra: Any) -> list[MapVersion]:
        rows = (await self.session.execute(text(
            "SELECT version, knots, metrics, n_samples, created_at FROM decision_maps "
            f"WHERE {_PAIR} {tail}"), _params(u, fp, ref, cand, **extra))).mappings().all()
        return [_row(r) for r in rows]

    async def latest(self, user_id: int, fp: str, ref: str, cand: str) -> Optional[MapVersion]:
        rows = await self._select(user_id, fp, ref, cand, "ORDER BY version DESC LIMIT 1")
        return rows[0] if rows else None

    async def get(self, user_id: int, fp: str, ref: str, cand: str,
                  version: int) -> Optional[MapVersion]:
        rows = await self._select(user_id, fp, ref, cand, "AND version = :v", v=version)
        return rows[0] if rows else None

    async def versions(self, user_id: int, fp: str, ref: str, cand: str) -> list[MapVersion]:
        return await self._select(user_id, fp, ref, cand, "ORDER BY version")

    async def create(self, user_id: int, fp: str, ref: str, cand: str, knots: dict,
                     metrics: dict, n_samples: int) -> MapVersion:
        stmt = text(f"""
            INSERT INTO decision_maps (user_id, fingerprint, reference_model, candidate_model,
                                       version, knots, metrics, n_samples)
            VALUES (:u, :fp, :ref, :cand,
                    COALESCE((SELECT max(version) FROM decision_maps WHERE {_PAIR}), 0) + 1,
                    :knots, :metrics, :n)
            RETURNING version, knots, metrics, n_samples, created_at
        """).bindparams(bindparam("knots", type_=JSONB), bindparam("metrics", type_=JSONB))
        row = (await self.session.execute(stmt, _params(
            user_id, fp, ref, cand, knots=knots, metrics=metrics, n=n_samples))).mappings().one()
        return _row(row)

    async def approval(self, user_id: int, fp: str, ref: str, cand: str) -> Optional[Approval]:
        r = (await self.session.execute(text(
            f"SELECT state, map_version, reason, updated_by, updated_at FROM decision_approvals "
            f"WHERE {_PAIR}"), _params(user_id, fp, ref, cand))).mappings().first()
        return Approval(r["state"], r["map_version"], r["reason"], r["updated_by"],
                        r["updated_at"]) if r else None

    async def _set(self, u: int, fp: str, ref: str, cand: str, state: str, version: int,
                   reason: Optional[str], by: str) -> Approval:
        await self.session.execute(_UPSERT_APPROVAL, _params(
            u, fp, ref, cand, state=state, ver=version, reason=reason, by=by))
        a = await self.approval(u, fp, ref, cand)
        assert a is not None
        return a

    async def approve(self, user_id: int, fp: str, ref: str, cand: str, version: Optional[int],
                      by: str, settings: DecisionSettings) -> Approval:
        mv = (await self.latest(user_id, fp, ref, cand) if version is None
              else await self.get(user_id, fp, ref, cand, version))
        if mv is None:
            raise GateNotMet(["no hay versiones del mapa"])
        reasons = calibration.meets_gates(mv.metrics, settings)
        if reasons:
            raise GateNotMet(reasons)
        return await self._set(user_id, fp, ref, cand, "approved", mv.version, None, by)

    async def _close(self, state: str, user_id: int, fp: str, ref: str, cand: str,
                     reason: str, by: str) -> Approval:
        """Suspending or revoking a pair that was never approved records it anyway."""
        cur = await self.approval(user_id, fp, ref, cand)
        if cur is not None:
            version = cur.map_version
        else:
            latest = await self.latest(user_id, fp, ref, cand)
            version = latest.version if latest else 0
        return await self._set(user_id, fp, ref, cand, state, version, reason, by)

    async def suspend(self, user_id: int, fp: str, ref: str, cand: str, reason: str,
                      by: str) -> Approval:
        return await self._close("suspended", user_id, fp, ref, cand, reason, by)

    async def revoke(self, user_id: int, fp: str, ref: str, cand: str, reason: str,
                     by: str) -> Approval:
        return await self._close("revoked", user_id, fp, ref, cand, reason, by)

    async def active_map(self, user_id: int, fp: str, ref: str, cand: str) -> Optional[MapVersion]:
        a = await self.approval(user_id, fp, ref, cand)
        if a is None or a.state != "approved":
            return None
        return await self.get(user_id, fp, ref, cand, a.map_version)


    async def active_maps(self, user_id: int, fps: list[str], ref: str,
                          cand: str) -> dict[str, MapVersion]:
        """Approved map per fingerprint, in one query (missing fingerprints are absent)."""
        rows = (await self.session.execute(text(
            "SELECT m.fingerprint, m.version, m.knots, m.metrics, m.n_samples, m.created_at "
            "FROM decision_approvals a JOIN decision_maps m "
            "ON m.user_id = a.user_id AND m.fingerprint = a.fingerprint "
            "AND m.reference_model = a.reference_model AND m.candidate_model = a.candidate_model "
            "AND m.version = a.map_version "
            "WHERE a.user_id = :u AND a.reference_model = :ref AND a.candidate_model = :cand "
            "AND a.state = 'approved' AND a.fingerprint = ANY(:fps)"),
            {"u": user_id, "ref": ref, "cand": cand, "fps": list(set(fps))})).mappings().all()
        return {r["fingerprint"]: _row(r) for r in rows}


def _pct(v: Optional[float]) -> str:
    return f"{round((v or 0.0) * 100)} %"


async def run_refit(session: AsyncSession, job: jobs.Job) -> dict:
    """Payload ``{fp, reference_model, candidate_model}``: fit, measure, create a version
    and, if the pair is approved, advance it or suspend it."""
    p = job.payload or {}
    u, fp, ref, cand = job.user_id, p["fp"], p["reference_model"], p["candidate_model"]
    qrepo, maps = QuestionsRepository(session), MapsRepository(session)
    fit = await qrepo.samples(u, fp, ref, cand, holdout=False)
    if not fit:
        return {"skipped": "sin muestras"}
    holdout = await qrepo.samples(u, fp, ref, cand, holdout=True)
    q = (await session.execute(text(
        "SELECT type, cut_points FROM decision_questions WHERE user_id = :u AND fingerprint = :fp"),
        {"u": u, "fp": fp})).mappings().first()
    if q is None:
        return {"skipped": "pregunta desconocida"}
    cuts = q["cut_points"] if isinstance(q["cut_points"], list) else None
    knots = calibration.fit_question(q["type"], fit)
    m = calibration.metrics(q["type"], fit, holdout, knots, cuts)
    mv = await maps.create(u, fp, ref, cand, knots, m, len(fit) + len(holdout))
    result: dict[str, Any] = {"version": mv.version, "n": mv.n_samples}

    appr = await maps.approval(u, fp, ref, cand)
    if appr is not None and appr.state == "approved":
        settings = await SettingsRepository(session).get(u)
        reasons = calibration.meets_gates(m, settings)
        prev = await maps.get(u, fp, ref, cand, appr.map_version)
        prev_ag = (prev.metrics.get("agreement") if prev else None)
        new_ag = m.get("agreement")
        if not reasons and prev_ag is not None and new_ag is not None \
                and (prev_ag - new_ag) >= settings.max_agreement_drop:
            reasons = [f"la versión v{mv.version} empeora: coincidencia "
                       f"{_pct(prev_ag)} → {_pct(new_ag)}"]
        if reasons:
            await maps._set(u, fp, ref, cand, "suspended", appr.map_version,
                            "; ".join(reasons), "system")
            result["suspended"] = True
        else:
            await maps._set(u, fp, ref, cand, "approved", mv.version, None, appr.updated_by)
            result["advanced"] = True
    return result


async def maybe_schedule_refit(session: AsyncSession, user_id: int, fp: str, ref: str,
                               cand: str) -> None:
    """Enqueue a refit once 50 samples arrived since the latest version (live dedupe)."""
    latest = await MapsRepository(session).latest(user_id, fp, ref, cand)
    n = await QuestionsRepository(session).count_samples(
        user_id, fp, ref, cand, since=latest.created_at if latest else None)
    if n >= REFIT_MIN_NEW_SAMPLES:
        await _enqueue_refit(session, user_id, fp, ref, cand)


async def _enqueue_refit(session: AsyncSession, user_id: int, fp: str, ref: str, cand: str):
    return await jobs.enqueue(
        session, user_id, "refit",
        {"fp": fp, "reference_model": ref, "candidate_model": cand},
        dedupe_key=f"refit:{fp}:{ref}:{cand}")


_PAIRS_WITH_NEW = text("""
SELECT s.user_id, s.fingerprint, s.reference_model, s.candidate_model
FROM decision_samples s
LEFT JOIN (SELECT user_id, fingerprint, reference_model, candidate_model, max(created_at) AS last_at
           FROM decision_maps GROUP BY 1, 2, 3, 4) m
  ON m.user_id = s.user_id AND m.fingerprint = s.fingerprint
 AND m.reference_model = s.reference_model AND m.candidate_model = s.candidate_model
GROUP BY s.user_id, s.fingerprint, s.reference_model, s.candidate_model, m.last_at
HAVING m.last_at IS NULL OR max(s.created_at) > m.last_at
""")


async def schedule_hourly_refits(session: AsyncSession) -> int:
    """Enqueue a refit for every pair with at least one sample newer than its latest version."""
    n = 0
    for r in (await session.execute(_PAIRS_WITH_NEW)).all():
        if await _enqueue_refit(session, r.user_id, r.fingerprint, r.reference_model,
                                r.candidate_model) is not None:
            n += 1
    return n
