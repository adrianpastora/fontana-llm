"""Liquid AI decision models. ``assets`` is sent as ``images``.

ASSUMPTION (spec 5.8 gives no path): ``https://api.liquid.ai/v1/systemone``
and a TypeSafe-shaped response. Fix ``URL`` / ``_liquid_body`` / ``_extract``.
"""
from .base import BaseProvider
from .decision_base import DecisionMixin


class LiquidDecisionProvider(DecisionMixin, BaseProvider):
    name = "liquid"
    URL = "https://api.liquid.ai/v1/systemone"

    def _decision_url(self, model: str) -> str:
        return self.URL

    def _decision_body(self, req, model: str) -> dict:
        body = super()._decision_body(req, model)
        if "assets" in body:
            body["images"] = body.pop("assets")
        return body
