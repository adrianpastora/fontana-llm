"""Output-tokens-per-minute allowance of each model, learned from its 429s.

Groq meters some organisations' models on output tokens per minute but
publishes neither the figure nor a header with what is left: the only source
is the error itself ("... (OTPM): Limit 1000, Used 998, Requested 530"). The
allowance refills continuously at limit/60 tokens per second, which is how
Groq computes its "try again in".

In-process by design, like the orchestrator's model cool-downs: after a
restart the first 429 teaches the limit again.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

_OTPM_RE = re.compile(r"(?is)output tokens per minute.*?limit\s+(\d+),\s*used\s+(\d+)")

# (user_id, provider, model)
Key = tuple[int, str, str]


@dataclass
class _Allowance:
    typical: Optional[float] = None  # usual answer size, moving average
    limit: Optional[int] = None
    learned_at: float = 0.0
    used: float = 0.0
    at: float = 0.0                  # when ``used`` was true


class OutputLimits:
    _MAX_KEYS = 10_000
    _TYPICAL_ALPHA = 0.3
    # Re-learn now and then, so a raised limit is noticed.
    _LIMIT_TTL_S = 86_400.0

    def __init__(self):
        self._data: dict[Key, _Allowance] = {}

    def _entry(self, key: Key) -> _Allowance:
        if key not in self._data and len(self._data) >= self._MAX_KEYS:
            self._data.clear()
        return self._data.setdefault(key, _Allowance())

    def _refill(self, a: _Allowance, now: float) -> None:
        if a.limit is not None and now - a.learned_at > self._LIMIT_TTL_S:
            a.limit = None
        if a.limit is not None:
            a.used = max(0.0, a.used - (now - a.at) * a.limit / 60)
        a.at = now

    def learn(self, key: Key, message: str, now: Optional[float] = None) -> bool:
        """Take limit and usage from an error message, if it has them."""
        found = _OTPM_RE.search(message or "")
        if not found or int(found[1]) <= 0:
            return False
        now = time.monotonic() if now is None else now
        a = self._entry(key)
        a.limit, a.used = int(found[1]), float(found[2])
        a.learned_at = a.at = now
        return True

    def spent(self, key: Key, tokens: int, now: Optional[float] = None) -> None:
        """Record the output tokens of a successful call."""
        if tokens <= 0:
            return
        now = time.monotonic() if now is None else now
        a = self._entry(key)
        a.typical = tokens if a.typical is None else (
            self._TYPICAL_ALPHA * tokens + (1 - self._TYPICAL_ALPHA) * a.typical
        )
        self._refill(a, now)
        if a.limit is not None:
            a.used += tokens

    def fits(self, key: Key, max_tokens: Optional[int], now: Optional[float] = None) -> bool:
        """Whether an answer of the usual size (or ``max_tokens`` if smaller)
        is within the allowance right now. True while the limit is unknown."""
        a = self._data.get(key)
        if a is None or a.limit is None:
            return True
        self._refill(a, time.monotonic() if now is None else now)
        if a.limit is None:
            return True
        need = a.typical or 0.0
        if max_tokens:
            need = min(need, max_tokens)
        return a.used + min(need, a.limit) <= a.limit
