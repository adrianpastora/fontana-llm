"""Perplexity decider models. Same body as TypeSafe, different path.

ASSUMPTION (spec 5.8 only says "cambia la ruta (/v1/decisions)"): host is
api.perplexity.ai and the response is the TypeSafe shape. Fix in ``_extract``.
"""
from .base import BaseProvider
from .decision_base import DecisionMixin


class PerplexityDecisionProvider(DecisionMixin, BaseProvider):
    name = "perplexity"
    URL = "https://api.perplexity.ai/v1/decisions"

    def _decision_url(self, model: str) -> str:
        return self.URL
