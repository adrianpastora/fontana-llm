"""Cloudflare Workers AI decision models (clef-flash, clef)."""
import re
from typing import Any, Optional

from .base import BaseProvider, ErrorKind, ProviderError
from .decision_base import DecisionMixin

_ACCOUNT_ID = re.compile(r"[0-9a-f]{32}")


class CloudflareDecisionProvider(DecisionMixin, BaseProvider):
    name = "cloudflare"
    URL = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/cloudflare/{model}"

    def _decision_url(self, model: str) -> str:
        account = (self.extra or {}).get("account_id")
        if not account:
            raise ProviderError(self.name, "falta account_id", kind=ErrorKind.AUTH)
        if not isinstance(account, str) or not _ACCOUNT_ID.fullmatch(account):  # it goes into the URL path
            raise ProviderError(self.name, "account_id no válido (32 caracteres hex en minúscula)",
                                kind=ErrorKind.AUTH)
        return self.URL.format(account_id=account, model=model)

    def _decision_body(self, req, model: str) -> dict:
        body = super()._decision_body(req, model)
        body.pop("model", None)  # the model is in the path
        return body

    def _extract(self, data: dict) -> tuple[Optional[str], Any, Any, Optional[str]]:
        # ASSUMPTION: Cloudflare wraps the TypeSafe-shaped payload in "result".
        if data.get("success") is False:
            raise ValueError(f"cloudflare success=false: {data.get('errors')}")
        return super()._extract(data["result"])
