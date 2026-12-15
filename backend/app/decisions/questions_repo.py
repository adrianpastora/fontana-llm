"""Question registry and calibration samples (spec 5.7)."""
from __future__ import annotations

import datetime as dt
import json
import random
from dataclasses import dataclass
from typing import Any, Callable, Optional

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.decisions.schema import Question

HOLDOUT_FRACTION = 0.2


@dataclass
class Sample:
    id: int
    ref_answer: dict
    cand_answer: dict
    source: str
    holdout: bool
    created_at: dt.datetime


_UPSERT = text("""
INSERT INTO decision_questions
    (user_id, fingerprint, type, last_id, profile, instructions, criteria)
VALUES (:u, :fp, :type, :last_id, :profile, :instructions, :criteria)
ON CONFLICT (user_id, fingerprint) DO UPDATE SET
    last_seen = now(),
    request_count = decision_questions.request_count + 1,
    last_id = EXCLUDED.last_id,
    profile = EXCLUDED.profile
RETURNING (xmax = 0) AS inserted
""").bindparams(bindparam("criteria", type_=JSONB))

_SUPERSEDE = text("""
UPDATE decision_questions SET superseded_by = :fp
WHERE user_id = :u AND last_id = :last_id AND profile IS NOT DISTINCT FROM :profile
  AND fingerprint <> :fp AND superseded_by IS NULL
""")


class QuestionsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def touch(self, user_id: int, fp: str, q: Question, last_id: str,
                    profile: Optional[str]) -> None:
        instructions = q.instructions
        if instructions is not None and not isinstance(instructions, str):
            instructions = json.dumps(instructions, ensure_ascii=False)
        inserted = (await self.session.execute(_UPSERT, {
            "u": user_id, "fp": fp, "type": q.type, "last_id": last_id, "profile": profile,
            "instructions": instructions, "criteria": q.criteria,
        })).scalar_one()
        if inserted:
            await self.session.execute(_SUPERSEDE, {
                "u": user_id, "fp": fp, "last_id": last_id, "profile": profile,
            })

    async def add_samples(
        self, user_id: int, fp: str, ref_model: str, cand_model: str,
        pairs: list[tuple[dict, dict]], source: str,
        rng: Callable[[], float] = random.random,
    ) -> int:
        if not pairs:
            return 0
        rows = [{
            "u": user_id, "fp": fp, "ref": ref_model, "cand": cand_model,
            "ra": r, "ca": c, "source": source, "holdout": rng() < HOLDOUT_FRACTION,
        } for r, c in pairs]
        await self.session.execute(
            text("""INSERT INTO decision_samples
                    (user_id, fingerprint, reference_model, candidate_model,
                     ref_answer, cand_answer, source, holdout)
                    VALUES (:u, :fp, :ref, :cand, :ra, :ca, :source, :holdout)"""
                 ).bindparams(bindparam("ra", type_=JSONB), bindparam("ca", type_=JSONB)),
            rows,
        )
        return len(rows)

    async def count_samples(self, user_id: int, fp: str, ref: str, cand: str,
                            since: Optional[dt.datetime] = None) -> int:
        sql = ("SELECT count(*) FROM decision_samples WHERE user_id = :u AND fingerprint = :fp "
               "AND reference_model = :ref AND candidate_model = :cand")
        params: dict[str, Any] = {"u": user_id, "fp": fp, "ref": ref, "cand": cand}
        if since is not None:
            sql += " AND created_at >= :since"
            params["since"] = since
        return int((await self.session.execute(text(sql), params)).scalar_one())

    async def samples(self, user_id: int, fp: str, ref: str, cand: str, *,
                      holdout: Optional[bool] = None, limit: int = 5000) -> list[Sample]:
        sql = ("SELECT id, ref_answer, cand_answer, source, holdout, created_at FROM decision_samples "
               "WHERE user_id = :u AND fingerprint = :fp AND reference_model = :ref "
               "AND candidate_model = :cand")
        params: dict[str, Any] = {"u": user_id, "fp": fp, "ref": ref, "cand": cand, "lim": limit}
        if holdout is not None:
            sql += " AND holdout = :holdout"
            params["holdout"] = holdout
        sql += " ORDER BY created_at DESC, id DESC LIMIT :lim"
        rows = (await self.session.execute(text(sql), params)).mappings().all()
        return [Sample(r["id"], r["ref_answer"], r["cand_answer"], r["source"],
                       r["holdout"], r["created_at"]) for r in rows]

    async def purge_samples(self, keep_per_pair: int = 5000) -> int:
        res = await self.session.execute(text("""
            DELETE FROM decision_samples WHERE id IN (
                SELECT id FROM (
                    SELECT id, row_number() OVER (
                        PARTITION BY user_id, fingerprint, reference_model, candidate_model
                        ORDER BY created_at DESC, id DESC) AS rn
                    FROM decision_samples) t
                WHERE rn > :keep)
        """), {"keep": keep_per_pair})
        return res.rowcount or 0
