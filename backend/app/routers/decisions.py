"""TypeSafe System One compatible gateway: ``/typesafe/v1/*``.

Same wire format as api.typesafe.ai so the official SDK works against FreeAI
with only ``base_url`` changed. Errors are always ``{"detail": ...}``.
"""
from __future__ import annotations

import json
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..decisions import router_core
from ..decisions.schema import DecisionRequest, parse_controls
from ..providers import ProviderError
from ..security import require_client
from ._common import require_user_id, status_for_kind

router = APIRouter(prefix="/typesafe", tags=["decisions"])

_RELEASE_DATE = "2026-09-15"


def _detail(status: int, detail, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail}, headers=headers)


@router.post("/v1/systemone")
async def systemone(
    request: Request,
    session: AsyncSession = Depends(get_session),
    client=Depends(require_client),
    user_id: int = Depends(require_user_id),
):
    try:
        body = await request.json()
    except ValueError:
        return _detail(400, "Invalid request body")
    if not isinstance(body, dict):
        return _detail(422, [{"loc": ["body"], "msg": "Input should be an object",
                              "type": "dict_type"}])

    # Controls first: a bad header or ``freeai`` block is a 400, never a 500,
    # and must not reach any provider. ``freeai`` is stripped before anything
    # is forwarded.
    raw_controls = body.pop("freeai", None)
    if raw_controls is not None and not isinstance(raw_controls, dict):
        return _detail(400, "Controles freeai no válidos (el campo freeai debe ser un objeto)")
    try:
        controls = parse_controls(request.headers.get("X-FreeAI-Decision"), raw_controls)
    except ValueError as exc:
        return _detail(400, str(exc))

    try:
        req = DecisionRequest.model_validate(body)
    except ValidationError as exc:
        errors = [
            {"loc": ["body", *e["loc"]], "msg": e["msg"], "type": e["type"]}
            for e in exc.errors()
        ]
        return _detail(422, errors)

    try:
        principal = router_core.resolve_principal(
            req.model, await router_core.effective_chain(session, user_id))
    except router_core.UnknownModel as exc:
        return _detail(400, str(exc))
    except router_core.NoCandidates:
        return _detail(503, {
            "message": "ningún proveedor de decisión pudo contestar",
            "attempts": [],
        })

    try:
        outcome = await router_core.decide(
            session, user_id, req, controls,
            client=request.app.state.orchestrator.http_client,
            principal=principal,
            client_hash=client.key_hash if client else None,
        )
    except router_core.AllCandidatesFailed as exc:
        return _detail(503, {
            "message": "ningún proveedor de decisión pudo contestar",
            "attempts": [asdict(a) for a in exc.attempts],
        })
    except ProviderError as exc:
        # CLIENT_ERROR (the only kind that stops the chain): the request is bad.
        return _detail(status_for_kind(exc.kind), exc.message)

    return JSONResponse(
        content=outcome.response.model_dump(mode="json"),
        headers={
            "X-FreeAI-Provider": outcome.provider,
            "X-FreeAI-Model": outcome.model,
            "X-FreeAI-Normalized": "true" if outcome.normalized else "false",
        },
    )


@router.get("/v1/models")
async def list_models(
    session: AsyncSession = Depends(get_session),
    client=Depends(require_client),
    user_id: int = Depends(require_user_id),
):
    keyed = await router_core._keyed_providers(session, user_id)
    models = [
        {
            "name": canon,
            "description": f"Modelo de decisión {canon}.",
            "release_date": _RELEASE_DATE,
        }
        for canon in router_core.known_canonicals()
        if router_core.candidate_routes(router_core.ChainEntry(canon), keyed)
    ]
    models += [
        {"name": "freeai", "description": "Modelo principal configurado en FreeAI.",
         "release_date": _RELEASE_DATE},
        {"name": "freeai-decide", "description": "Alias de freeai.", "release_date": _RELEASE_DATE},
    ]
    return {"models": models}
