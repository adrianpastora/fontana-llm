#!/usr/bin/env python3
"""Make one real, minimal call to each decision provider you have a key for.

    python scripts/check_decision_providers.py
    python scripts/check_decision_providers.py typesafe cloudflare

Manual only (it spends real quota; paid providers cost a fraction of a cent).
Keys come from the environment, never from the database:

    FREEAI_CHECK_CLOUDFLARE_KEY   FREEAI_CHECK_CLOUDFLARE_ACCOUNT_ID
    FREEAI_CHECK_LIQUID_KEY       FREEAI_CHECK_PERPLEXITY_KEY
    FREEAI_CHECK_TYPESAFE_KEY     FREEAI_CHECK_OPENROUTER_KEY

For each provider it prints the status, the token ``usage``, any quota or
rate-limit headers and the latency. Key values are never printed. Exit code 1
when a provider that had a key failed.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from app.decisions.schema import DecisionRequest  # noqa: E402
from app.providers import DECISION_REGISTRY, ProviderError, catalog  # noqa: E402

_QUOTA_HINTS = ("ratelimit", "rate-limit", "quota", "remaining", "retry-after", "credit")


def _build_request(model: str) -> DecisionRequest:
    return DecisionRequest.model_validate({
        "model": model,
        "state": "Fontana check",
        "questions": {"q": {"type": "noul", "instructions": "Is this a check?"}},
    })


async def _check(name: str, key: str, extra: dict) -> bool:
    models = catalog.decision_models(name)
    model = models[0].id
    provider = DECISION_REGISTRY[name](key, None, extra or None)
    seen: list[httpx.Headers] = []

    async def _capture(resp: httpx.Response) -> None:
        seen.append(resp.headers)

    started = time.time()
    async with httpx.AsyncClient(event_hooks={"response": [_capture]}) as client:
        try:
            result = await provider.decide(_build_request(model), model, client)
        except ProviderError as exc:
            ms = int((time.time() - started) * 1000)
            print(f"[{name}] FAIL  model={model}  kind={exc.kind.value}  "
                  f"status={exc.status}  {ms} ms\n         {exc.message}")
            return False
    ms = int((time.time() - started) * 1000)
    print(f"[{name}] ok    model={result.model}  {ms} ms")
    print(f"         usage: input={result.usage_input_tokens} output={result.usage_output_tokens}"
          f"{' (estimated)' if result.usage_estimated else ''}")
    hdrs = {k: v for k, v in (seen[-1].items() if seen else ())
            if any(h in k.lower() for h in _QUOTA_HINTS)}
    print(f"         quota headers: {hdrs or 'none'}")
    return True


async def main(only: list[str]) -> int:
    failed = 0
    checked = 0
    for name, entry in catalog.CATALOG.items():
        if "decision" not in entry.kinds or (only and name not in only):
            continue
        key = os.environ.get(f"FREEAI_CHECK_{name.upper()}_KEY")
        if not key:
            print(f"[{name}] skipped (FREEAI_CHECK_{name.upper()}_KEY not set)")
            continue
        extra = {}
        for field in entry.extra_fields:
            value = os.environ.get(f"FREEAI_CHECK_{name.upper()}_{field.upper()}")
            if not value:
                print(f"[{name}] skipped (FREEAI_CHECK_{name.upper()}_{field.upper()} not set)")
                break
            extra[field] = value
        else:
            checked += 1
            if not await _check(name, key, extra):
                failed += 1
    print(f"\n{checked} checked, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
