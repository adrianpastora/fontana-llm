from .base import (
    AudioInput,
    BaseProvider,
    EmbeddingResult,
    ErrorKind,
    ProviderError,
    ProviderResponse,
    StreamChunk,
    TranscriptionResult,
)
from .groq_provider import GroqProvider
from .gemini_provider import GeminiProvider
from .mistral_provider import MistralProvider
from .openrouter_provider import OpenRouterProvider
from .cohere_provider import CohereProvider
from .nvidia_provider import NvidiaProvider
from .cloudflare_provider import CloudflareDecisionProvider
from .liquid_provider import LiquidDecisionProvider
from .perplexity_provider import PerplexityDecisionProvider
from .typesafe_provider import TypeSafeProvider

PROVIDER_REGISTRY: dict[str, type[BaseProvider]] = {
    "groq": GroqProvider,
    "gemini": GeminiProvider,
    "mistral": MistralProvider,
    "openrouter": OpenRouterProvider,
    "cohere": CohereProvider,
    "nvidia": NvidiaProvider,
}

# Decision (System One) adapters. Chat PROVIDER_REGISTRY stays unchanged;
# OpenRouter is in both (its class gained decide()).
DECISION_REGISTRY: dict[str, type[BaseProvider]] = {
    "cloudflare": CloudflareDecisionProvider,
    "liquid": LiquidDecisionProvider,
    "perplexity": PerplexityDecisionProvider,
    "typesafe": TypeSafeProvider,
    "openrouter": OpenRouterProvider,
}


def build_decision_provider(
    name: str, api_key: str | None, default_model: str | None, extra: dict | None,
) -> BaseProvider | None:
    cls = DECISION_REGISTRY.get(name)
    return cls(api_key, default_model, extra) if cls else None


__all__ = [
    "AudioInput",
    "BaseProvider",
    "EmbeddingResult",
    "ErrorKind",
    "ProviderError",
    "ProviderResponse",
    "StreamChunk",
    "TranscriptionResult",
    "PROVIDER_REGISTRY",
    "DECISION_REGISTRY",
    "build_decision_provider",
]
