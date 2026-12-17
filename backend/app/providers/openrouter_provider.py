"""OpenRouter — gateway exposing many free :free models behind one OpenAI-compatible API."""
from .decision_base import DecisionMixin
from .openai_compat import OpenAICompatibleProvider


class OpenRouterProvider(DecisionMixin, OpenAICompatibleProvider):
    name = "openrouter"
    DECISION_URL = "https://openrouter.ai/api/v1/systemone"
    BASE_URL = "https://openrouter.ai/api/v1/chat/completions"
    supports_vision = True  # many OpenRouter models accept image_url natively
    request_timeout = 90.0

    def _extra_headers(self) -> dict[str, str]:
        return {
            "HTTP-Referer": "https://freeai.local",
            "X-Title": "Fontana Orchestrator",
        }

    def _decision_url(self, model: str) -> str:
        return self.DECISION_URL

    def _decision_headers(self) -> dict[str, str]:
        return {**self._auth_headers(), **self._extra_headers()}
