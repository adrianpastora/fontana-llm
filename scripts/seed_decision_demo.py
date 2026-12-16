#!/usr/bin/env python3
"""LOCAL DEMOS ONLY. Never run this against a real or production database.

Seeds the Decisiones tab with synthetic data for one existing panel user:

  * the chain clef-flash (principal) -> d1.3, written straight into decision_settings;
  * a question with 250 synthetic samples and a fitted map (ready to approve);
  * a second question with 60 noisy samples (still calibrating, so approval
    shows the unmet requirements);
  * one dead refit job.

    python scripts/seed_decision_demo.py --database-url postgresql://freeai:...@localhost:5444/freeai --username demo

The user must already exist (register it in the panel first). Re-running it
replaces the demo rows. It imports the app code, so run it from a Python
environment that has backend/requirements.txt installed.
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.decisions import fingerprint as fpmod  # noqa: E402
from app.decisions import jobs  # noqa: E402
from app.decisions.maps_repo import run_refit  # noqa: E402
from app.decisions.questions_repo import QuestionsRepository  # noqa: E402
from app.decisions.schema import Question  # noqa: E402

PRINCIPAL, CANDIDATE = "clef-flash", "d1.3"
QUESTIONS = [
    ("¿La oferta cumple los requisitos del pliego?", 250, 0.04, "oferta-cumple"),
    ("¿El plazo de entrega es razonable?", 60, 0.22, "plazo-razonable"),
]


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


async def main(url: str, username: str) -> None:
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url)
    rng = random.Random(7)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        uid = (await s.execute(text("SELECT id FROM users WHERE username = :n"),
                               {"n": username})).scalar_one_or_none()
        if uid is None:
            raise SystemExit(f"el usuario {username!r} no existe; regístralo en el panel primero")

        for table in ("decision_samples", "decision_maps", "decision_approvals",
                      "decision_questions", "decision_jobs"):
            await s.execute(text(f"DELETE FROM {table} WHERE user_id = :u"), {"u": uid})
        await s.execute(text(
            "INSERT INTO decision_settings (user_id, chain) VALUES (:u, CAST(:c AS jsonb)) "
            "ON CONFLICT (user_id) DO UPDATE SET chain = EXCLUDED.chain"),
            {"u": uid, "c": f'[{{"model": "{PRINCIPAL}", "providers": null}}, '
                            f'{{"model": "{CANDIDATE}", "providers": null}}]'})

        qrepo = QuestionsRepository(s)
        for instructions, n, noise, last_id in QUESTIONS:
            q = Question(type="noul", instructions=instructions)
            fp = fpmod.fingerprint(q)
            await qrepo.touch(uid, fp, q, last_id, None)
            pairs = []
            for _ in range(n):
                ref = rng.random()
                # The candidate reads the same offer on a compressed, shifted scale.
                cand = _clamp(0.15 + 0.7 * ref + rng.gauss(0, noise))
                pairs.append(({"noul": round(ref, 4)}, {"noul": round(cand, 4)}))
            seen = iter(range(n))
            # Every fifth sample is held out for measuring, as in production.
            await qrepo.add_samples(uid, fp, PRINCIPAL, CANDIDATE, pairs, "demo",
                                    rng=lambda: 0.0 if next(seen) % 5 == 0 else 1.0)
            await s.execute(text(
                "UPDATE decision_questions SET request_count = :n WHERE user_id = :u AND fingerprint = :fp"),
                {"n": n + 12, "u": uid, "fp": fp})
            await run_refit(s, jobs.Job(0, uid, "refit", {
                "fp": fp, "reference_model": PRINCIPAL, "candidate_model": CANDIDATE}, 0, None))

        await s.execute(text(
            "INSERT INTO decision_jobs (user_id, kind, payload, status, attempts, last_error, finished_at) "
            "VALUES (:u, 'refit', NULL, 'dead', 5, 'demo: el proveedor no contesta', now())"),
            {"u": uid})
        await s.commit()
    await engine.dispose()
    print(f"sembrado para {username}: {len(QUESTIONS)} preguntas, cadena {PRINCIPAL} -> {CANDIDATE}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--database-url", required=True)
    ap.add_argument("--username", required=True)
    args = ap.parse_args()
    asyncio.run(main(args.database_url, args.username))
