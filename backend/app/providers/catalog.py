"""Provider catalog — the single source of truth for built-in providers.

Free tiers and model line-ups change every few months (models get retired,
free plans start requiring a card). Everything that depends on that churn
lives here, in one place:

  • default limits / weight / tags seeded into the ``providers`` table
  • the ordered model chain per provider (default first, then the models
    the orchestrator falls back to when one comes back as retired/unknown)
  • models known to be retired, so stale user overrides are skipped
  • per-model price hints seeded into ``model_prices``
  • the human-readable free-tier note shown in the panel

How to update (see docs/providers/CATALOG.md):
  1. Edit the entries below.
  2. Bump ``CATALOG_VERSION`` to today's date.
  3. Run ``python scripts/check_catalog.py`` to confirm every model exists.
  4. Restart — ``ConfigRepository.sync_catalog`` pushes the new defaults to
     the database on boot when the stored version differs. No migration
     needed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Bump on every edit below. Stored in app_config.catalog_version; a mismatch
# at startup triggers a sync of catalog rows + seed prices.
CATALOG_VERSION = "2026-12-30"


@dataclass(frozen=True)
class DataUse:
    """What the provider does with what you send, when it is more than
    serving the request. Shown in the panel; routes carrying one are never
    picked automatically for a decision chain."""
    # "trains_by_default" (opt-out may exist) or "logged" (no opt-out).
    policy: str
    note: str
    opt_out_url: Optional[str] = None


NVIDIA_FREE_LOGGED = DataUse(
    "logged",
    "NVIDIA logs free-endpoint use for security and to improve its products. "
    "The logged data is not linked to your identity.",
)


@dataclass(frozen=True)
class DecisionSpec:
    """What a decision model (TypeSafe System One API) can do."""
    types: tuple[str, ...] = ("noul", "choice", "score")
    # None = no verified limit.
    max_questions: Optional[int] = None
    images: bool = False
    # Provider budget units (e.g. Cloudflare Neurons) per million input tokens.
    units_per_million_input: Optional[int] = None


@dataclass(frozen=True)
class CatalogModel:
    id: str
    context_window: Optional[int] = None
    capabilities: tuple[str, ...] = ("chat",)
    note: str = ""
    # When False the model is listed (dropdown / pricing) but never picked
    # automatically as a fallback — e.g. paid-only or expensive SKUs.
    auto_fallback: bool = True
    # USD per million tokens (input, output). None = no price on file.
    price: Optional[tuple[float, float]] = None
    decision: Optional[DecisionSpec] = None
    # Canonical model name shared by every route to the same model
    # (None = the model's own id).
    canonical: Optional[str] = None
    # None = inherit CatalogProvider.paid.
    paid: Optional[bool] = None
    # None = inherit CatalogProvider.data_use.
    data_use: Optional[DataUse] = None


@dataclass(frozen=True)
class CatalogProvider:
    name: str
    # Ordered by preference: models[0] is the default model.
    models: tuple[CatalogModel, ...]
    rpm_limit: Optional[int] = None
    rpd_limit: Optional[int] = None
    tpd_limit: Optional[int] = None
    weight: float = 1.0
    tags: tuple[str, ...] = ()
    free_tier: str = ""
    # Where the provider enforces rate limits / quotas:
    #   "model" — each model has its own bucket (Groq, Gemini, NVIDIA):
    #             a 429 on one model means try the next model.
    #   "key"   — one bucket per account (OpenRouter free-models-per-day,
    #             Mistral, Cohere): a 429 parks the provider.
    quota_scope: str = "key"
    # Models the provider no longer serves. Skipped even if a user pinned
    # them as default_model, and cleared from user overrides on sync.
    retired_models: tuple[str, ...] = ()
    # Date the entry was last checked against the provider's own docs.
    verified: str = CATALOG_VERSION
    # What the provider serves: ("chat",), ("decision",) or both.
    kinds: tuple[str, ...] = ("chat",)
    # Paid providers never enter an automatic chain on their own.
    paid: bool = False
    # Daily budget in provider units (UTC calendar day), e.g. Neurons.
    daily_budget_units: Optional[int] = None
    # Extra credentials besides the API key (e.g. Cloudflare account id).
    extra_fields: tuple[str, ...] = ()
    paid_note: str = ""
    data_use: Optional[DataUse] = None

    @property
    def default_model(self) -> str:
        return self.models[0].id


CATALOG: dict[str, CatalogProvider] = {
    "groq": CatalogProvider(
        name="groq",
        quota_scope="model",
        models=(
            CatalogModel("openai/gpt-oss-120b", 131_072, ("chat", "reasoning", "tools")),
            CatalogModel("openai/gpt-oss-20b", 131_072, ("chat", "reasoning", "tools"), note="fastest"),
            CatalogModel("qwen/qwen3.8-27b", 131_072, ("chat", "reasoning"), note="preview"),
        ),
        rpm_limit=30, rpd_limit=1_000, tpd_limit=200_000, weight=1.0,
        tags=("fast", "cheap", "coding", "reasoning", "audio"),
        free_tier="Free, no card: 30 req/min, ~1,000 req/day, ~200K tokens/day per model.",
        retired_models=(
            "llama-3.3-70b-versatile", "llama-3.1-70b-versatile",
            "llama-3.1-8b-instant", "mixtral-8x7b-32768", "gemma2-9b-it",
            "qwen/qwen3-32b", "qwen/qwen3.6-27b",
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
        ),
    ),
    "gemini": CatalogProvider(
        name="gemini",
        # https://ai.google.dev/gemini-api/terms (Unpaid Services)
        data_use=DataUse(
            "logged",
            "Free tier: Google uses your prompts and responses to improve its products, "
            "and human reviewers may read them. The paid tier is not used this way.",
        ),
        quota_scope="model",
        models=(
            CatalogModel("gemini-3.5-flash", 1_048_576, ("chat", "vision", "tools", "long_context", "reasoning")),
            CatalogModel("gemini-3.5-flash-lite", 1_048_576, ("chat", "vision", "long_context")),
            CatalogModel("gemini-3-flash-preview", 1_048_576, ("chat", "vision", "tools", "long_context", "reasoning"), note="preview"),
            CatalogModel("gemini-3.1-flash-lite", 1_048_576, ("chat", "vision", "long_context")),
            CatalogModel("gemini-2.5-flash", 1_048_576, ("chat", "vision", "tools", "long_context", "reasoning"),
                         note="legacy: only for projects that already used it", price=(0.30, 2.50)),
        ),
        rpm_limit=10, rpd_limit=250, tpd_limit=None, weight=0.9,
        tags=("quality", "vision", "long_context", "reasoning", "embeddings"),
        free_tier=(
            "Free with a Google account, no card. Flash / Flash-Lite only; "
            "per-project quotas are shown in AI Studio."
        ),
        retired_models=(
            "gemini-2.0-flash", "gemini-2.0-flash-001", "gemini-2.0-flash-lite",
            "gemini-2.0-flash-lite-001", "gemini-2.0-flash-exp",
        ),
    ),
    "mistral": CatalogProvider(
        name="mistral",
        # https://help.mistral.ai/en/articles/347617
        data_use=DataUse(
            "trains_by_default",
            "Free plan: Mistral may use your inputs and outputs to train its models. "
            "Turn it off in the admin console under Privacy.",
            "https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training",
        ),
        models=(
            CatalogModel("mistral-small-latest", 128_000, ("chat", "tools"), price=(0.20, 0.60)),
            CatalogModel("mistral-medium-latest", 128_000, ("chat", "tools", "reasoning")),
            CatalogModel("codestral-latest", 256_000, ("chat", "coding"), price=(0.30, 0.90)),
            CatalogModel("open-mistral-nemo", 128_000, ("chat",), price=(0.15, 0.15)),
            CatalogModel("mistral-large-latest", 128_000, ("chat", "tools", "reasoning"),
                         auto_fallback=False, price=(2.00, 6.00)),
        ),
        rpm_limit=2, rpd_limit=1_000_000_000, tpd_limit=33_000_000, weight=0.8,
        tags=("coding", "fast", "cheap", "embeddings"),
        free_tier="Free plan, no card: $10/month of API credits, per-project rate caps.",
    ),
    "cloudflare": CatalogProvider(
        name="cloudflare",
        kinds=("decision",),
        models=(
            CatalogModel("clef-flash", capabilities=("decision",), price=(0.0, 0.0),
                         decision=DecisionSpec(max_questions=64, units_per_million_input=3455)),
            CatalogModel("clef", capabilities=("decision",), price=(0.0, 0.0),
                         decision=DecisionSpec(max_questions=64, units_per_million_input=21818)),
        ),
        daily_budget_units=10_000, extra_fields=("account_id",), weight=0.5,
        free_tier="Free, no card: 10,000 Neurons/day shared across models, reset 00:00 UTC.",
    ),
    "liquid": CatalogProvider(
        name="liquid",
        kinds=("decision",),
        models=(
            CatalogModel("d1.2", capabilities=("decision",), decision=DecisionSpec(max_questions=128)),
            CatalogModel("d1.3", capabilities=("decision",), decision=DecisionSpec(max_questions=128)),
            CatalogModel("d1.3-ultra", capabilities=("decision",), decision=DecisionSpec(max_questions=128)),
        ),
        weight=0.5,
        free_tier="$2 of credit once at sign-up; limits per key in the console.",
        paid_note="includes $2 of credit on signup",
    ),
    "perplexity": CatalogProvider(
        name="perplexity",
        kinds=("decision",),
        paid=True,
        models=(
            CatalogModel("pplx-decider-flash-v1.3", capabilities=("decision",), price=(0.02, 0.0),
                         decision=DecisionSpec()),
            CatalogModel("pplx-decider-v1.3", capabilities=("decision",), price=(0.02, 0.0),
                         decision=DecisionSpec()),
        ),
        weight=0.5, rpm_limit=600,
        free_tier="No free tier (about $0.02 per million tokens); 10 req/s per organization.",
    ),
    "typesafe": CatalogProvider(
        name="typesafe",
        kinds=("decision",),
        paid=True,
        models=(
            CatalogModel("jev-1.14", capabilities=("decision",), price=(0.042, 0.0),
                         decision=DecisionSpec()),
        ),
        weight=0.5,
        free_tier="No free tier ($0.042 per million input tokens, prepaid).",
    ),
    "openrouter": CatalogProvider(
        name="openrouter",
        models=(
            CatalogModel("google/gemma-4-31b-it:free", 262_144, ("chat",), price=(0.0, 0.0)),
            CatalogModel("nvidia/nemotron-3-ultra-550b-a55b:free", 1_000_000, ("chat", "reasoning"), price=(0.0, 0.0),
                         data_use=NVIDIA_FREE_LOGGED),
            CatalogModel("google/gemma-4-26b-a4b-it:free", 262_144, ("chat",), price=(0.0, 0.0)),
            CatalogModel("nvidia/nemotron-3.5-super-vl:free", 1_000_000, ("chat", "reasoning"), price=(0.0, 0.0),
                         data_use=NVIDIA_FREE_LOGGED),
            # Decision routes: same key, paid, never part of the chat chain.
            CatalogModel("typesafe/jev-1.14", capabilities=("decision",), auto_fallback=False,
                         paid=True, canonical="jev-1.14", decision=DecisionSpec()),
            CatalogModel("cloudflare/clef-flash", capabilities=("decision",), auto_fallback=False,
                         paid=True, canonical="clef-flash",
                         decision=DecisionSpec(max_questions=64, units_per_million_input=3455)),
            CatalogModel("liquid/d1.2", capabilities=("decision",), auto_fallback=False,
                         paid=True, canonical="d1.2", decision=DecisionSpec(max_questions=128)),
            CatalogModel("inception/mercury-decide", capabilities=("decision",), auto_fallback=False,
                         paid=True, canonical="mercury-decide", decision=DecisionSpec()),
            # Free, served by NVIDIA only; never picked automatically (data_use).
            # https://openrouter.ai/nvidia/nemotron-3.5-decision-8b:free
            CatalogModel("nvidia/nemotron-3.5-decision-8b:free", 131_072, capabilities=("decision",),
                         auto_fallback=False, price=(0.0, 0.0), canonical="nemotron-3.5-decision-8b",
                         decision=DecisionSpec(), data_use=NVIDIA_FREE_LOGGED),
        ),
        kinds=("chat", "decision"),
        rpm_limit=20, rpd_limit=50, tpd_limit=None, weight=0.7,
        tags=("quality", "variety", "reasoning"),
        free_tier=(
            "Free, no card: 20 req/min, 50 req/day on ':free' models "
            "(1,000/day once you have bought $10 of credits)."
        ),
        retired_models=(
            "meta-llama/llama-3.3-70b-instruct:free", "meta-llama/llama-3.2-3b-instruct:free",
            "google/gemini-2.0-flash-exp:free", "mistralai/mistral-small-3.1-24b-instruct:free",
            "qwen/qwen-2.5-72b-instruct:free",
            "nvidia/nemotron-3-super-120b-a12b:free",
        ),
    ),
    "cohere": CatalogProvider(
        name="cohere",
        # https://cohere.com/privacy
        data_use=DataUse(
            "trains_by_default",
            "Trial keys: Cohere may use your inputs and outputs (de-identified) for research and development.",
        ),
        models=(
            CatalogModel("command-r-08-2024", 128_000, ("chat", "tools", "rag"), price=(0.15, 0.60)),
            CatalogModel("command-r7b-12-2024", 128_000, ("chat",), note="smallest", price=(0.0375, 0.15)),
            CatalogModel("command-a-03-2025", 256_000, ("chat", "tools", "rag", "reasoning"),
                         auto_fallback=False, price=(2.50, 10.00)),
            CatalogModel("command-r-plus-08-2024", 128_000, ("chat", "tools", "rag", "reasoning"),
                         auto_fallback=False, price=(2.50, 10.00)),
        ),
        rpm_limit=20, rpd_limit=33, tpd_limit=None, weight=0.6,
        tags=("rag",),
        free_tier="Trial key, no card: 1,000 calls/month, 20 req/min on chat.",
    ),
    "nvidia": CatalogProvider(
        name="nvidia",
        # NVIDIA API Trial Terms of Service
        data_use=DataUse(
            "logged",
            "Trial API: NVIDIA may use what you send to improve its services and models.",
        ),
        quota_scope="model",
        models=(
            CatalogModel("nvidia/nemotron-3-ultra-550b-a55b", 262_144, ("chat", "reasoning"), price=(0.0, 0.0)),
            CatalogModel("qwen/qwen4-35b-a3b", 1_048_576, ("chat", "reasoning"), price=(0.0, 0.0)),
            CatalogModel("nvidia/nemotron-3.5-super-vl-120b-a12b", 1_048_576, ("chat", "reasoning"), price=(0.0, 0.0)),
            CatalogModel("nvidia/nemotron-3.5-lightning-30b-a3b", 262_144, ("chat", "reasoning"), price=(0.0, 0.0)),
            # Didn't answer within 45 s when checked on 2026-12-30.
            CatalogModel("z-ai/glm-5.3-flash", 131_072, ("chat", "coding"), auto_fallback=False,
                         price=(0.0, 0.0), note="slow"),
        ),
        rpm_limit=40, rpd_limit=None, tpd_limit=None, weight=0.85,
        tags=("quality", "reasoning", "coding", "variety"),
        free_tier="Free NVIDIA Developer Program, no card: ~40 req/min per model, trial credits on signup.",
        # Answer 410 "has reached its end of life".
        retired_models=(
            "nvidia/nemotron-3-super-120b-a12b", "deepseek-ai/deepseek-v4.1-flash",
            "openai/gpt-oss-20b",
        ),
    ),
}


# Built-in providers that were removed. sync_catalog() deletes their rows on
# the next boot after a CATALOG_VERSION bump (which also removes users'
# stored keys for them, via ON DELETE CASCADE).
RETIRED_PROVIDERS: dict[str, str] = {
    "cerebras": "no free tier since 2026-07-16 (trial needs a payment method)",
    "huggingface": "free accounts only get $0.10/month of routed credit",
}

def get(provider: str) -> Optional[CatalogProvider]:
    return CATALOG.get(provider)


def quota_scope(provider: str) -> str:
    """"model" or "key" — see CatalogProvider.quota_scope. Unknown providers
    are treated as per-key, the conservative choice."""
    entry = CATALOG.get(provider)
    return entry.quota_scope if entry else "key"


def is_retired(provider: str, model: Optional[str]) -> bool:
    entry = CATALOG.get(provider)
    return bool(entry and model and model in entry.retired_models)


def model_chain(provider: str, configured: Optional[str]) -> list[str]:
    """Ordered list of models to try for one provider.

    ``configured`` (the user's or catalog row's default_model) goes first
    unless it is known to be retired; then the catalog models flagged
    ``auto_fallback``. Providers outside the catalog get just the
    configured model (or an empty list → adapter picks its own default).
    """
    entry = CATALOG.get(provider)
    chain: list[str] = []
    if configured and not is_retired(provider, configured):
        chain.append(configured)
    if entry:
        for m in entry.models:
            if "chat" in m.capabilities and m.auto_fallback and m.id not in chain:
                chain.append(m.id)
    return chain


def _find_model(provider: str, model_id: str) -> Optional[CatalogModel]:
    entry = CATALOG.get(provider)
    if entry is None:
        return None
    return next((m for m in entry.models if m.id == model_id), None)


def canonical_model(provider: str, model_id: str) -> str:
    """Name shared by every route to the same decision model."""
    m = _find_model(provider, model_id)
    return (m.canonical if m and m.canonical else model_id)


def is_paid(provider: str, model_id: str) -> bool:
    entry = CATALOG.get(provider)
    if entry is None:
        return False
    m = _find_model(provider, model_id)
    if m is not None and m.paid is not None:
        return m.paid
    return entry.paid


def data_use_for(provider: str, model_id: Optional[str] = None) -> Optional[DataUse]:
    """The model's data-use notice if it has one, else the provider's."""
    entry = CATALOG.get(provider)
    if entry is None:
        return None
    m = _find_model(provider, model_id) if model_id else None
    if m is not None and m.data_use is not None:
        return m.data_use
    return entry.data_use


def data_use_json(du: Optional[DataUse]) -> Optional[dict]:
    if du is None:
        return None
    return {"policy": du.policy, "note": du.note, "opt_out_url": du.opt_out_url}


def decision_models(provider: str) -> tuple[CatalogModel, ...]:
    entry = CATALOG.get(provider)
    if entry is None:
        return ()
    return tuple(m for m in entry.models if m.decision is not None)


def decision_routes(canonical: str) -> list[tuple[str, str]]:
    """``(provider, model_id)`` routes to one decision model, in catalog
    order: free first, then paid; direct providers before aggregators
    (those that also serve chat, i.e. OpenRouter) within each group."""
    routes = [
        (name, m.id)
        for name, entry in CATALOG.items()
        for m in decision_models(name)
        if (m.canonical or m.id) == canonical
    ]
    routes.sort(key=lambda r: (is_paid(*r), "chat" in CATALOG[r[0]].kinds))
    return routes
