"""TypeSafe System One (jev-*). Body forwarded as-is (minus ``freeai``)."""
from .base import BaseProvider
from .decision_base import DecisionMixin


class TypeSafeProvider(DecisionMixin, BaseProvider):
    name = "typesafe"
    URL = "https://api.typesafe.ai/v1/systemone"

    def _decision_url(self, model: str) -> str:
        return self.URL
