"""Panel-side decision provider tools: ``/api/decisions/*`` (panel auth)."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import CurrentUser
from ..db import get_session
from ..decisions import router_core
from ..decisions.schema import DecisionRequest, FreeAIControls
from ..providers import ProviderError, catalog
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
    # paid-only one (and ``typesafe/jev-1.14`` is never read as OpenRouter's route).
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
            strategy="decision", principal=principal,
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
