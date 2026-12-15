"""Shared plumbing for decision adapters (``decide()``).

Each adapter only supplies its URL, auth, body mapping and a small
``_extract`` function turning the provider's JSON into
``(model, answers, usage, request_id)``. Everything else (network errors,
HTTP status mapping, validation, usage estimation) lives here.
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Optional

import httpx

from ..decisions.schema import validate_answers
from .base import DecisionResult, ErrorKind, ProviderError, estimate_tokens

if TYPE_CHECKING:
    from ..decisions.schema import DecisionRequest

DECISION_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)


class DecisionMixin:
    """Mix into a BaseProvider subclass. Needs ``name``, ``api_key``,
    ``extra`` and ``_raise_for_status``."""

    supports_decisions = True

    # ── per-provider hooks ──
    def _decision_url(self, model: str) -> str:
        raise NotImplementedError

    def _decision_body(self, req: "DecisionRequest", model: str) -> dict:
        body = req.model_dump(exclude={"freeai"}, exclude_none=True)
        body["model"] = model
        return body

    def _decision_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _extract(self, data: dict) -> tuple[Optional[str], Any, Any, Optional[str]]:
        """-> (model, answers, usage dict or None, request id)."""
        return data.get("model"), data.get("answers"), data.get("usage"), data.get("id") or data.get("request_id")

    # ── flow ──
    async def decide(self, req: "DecisionRequest", model: str, client: httpx.AsyncClient) -> DecisionResult:
        if not self.api_key:
            raise ProviderError(self.name, "missing API key", kind=ErrorKind.AUTH)
        url = self._decision_url(model)  # may raise before any network call
        body = self._decision_body(req, model)
        try:
            resp = await client.post(
                url, json=body, headers=self._decision_headers(), timeout=DECISION_TIMEOUT,
            )
        except httpx.TimeoutException as e:
            raise ProviderError(self.name, f"timeout: {e}", kind=ErrorKind.NETWORK) from e
        except httpx.HTTPError as e:
            raise ProviderError(self.name, f"network: {e}", kind=ErrorKind.NETWORK) from e
        self._raise_for_status(resp)
        try:
            data = resp.json()
            resp_model, answers, usage, request_id = self._extract(data)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise ProviderError(self.name, f"unexpected response shape: {e}", kind=ErrorKind.PARSING) from e
        if not isinstance(answers, dict):
            raise ProviderError(self.name, "response has no answers", kind=ErrorKind.PARSING)
        try:
            clean = validate_answers(req, answers)
        except ProviderError as e:
            raise ProviderError(self.name, e.message, kind=e.kind) from e

        in_tok = usage.get("input_tokens") if isinstance(usage, dict) else None
        out_tok = usage.get("output_tokens") if isinstance(usage, dict) else None
        estimated = not (isinstance(in_tok, int) and not isinstance(in_tok, bool) and in_tok >= 0)
        if estimated:
            instr = " ".join(str(q.instructions) for q in req.questions.values() if q.instructions)
            in_tok = max(1, estimate_tokens(json.dumps(req.state) + instr))
        return DecisionResult(
            model=resp_model or model,
            answers=clean,
            usage_input_tokens=in_tok,
            usage_output_tokens=out_tok if isinstance(out_tok, int) and not isinstance(out_tok, bool) else 0,
            usage_estimated=estimated,
            request_id=request_id or resp.headers.get("x-request-id"),
            raw=data if isinstance(data, dict) else None,
        )
