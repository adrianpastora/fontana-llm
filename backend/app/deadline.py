"""Maximum time a chat request may spend looking for an answer.

The time is shared out so one slow provider can't use it all: while other
providers are left, a provider's first model may take up to 2/3 of what
remains, and its further models only run within the first half.
"""
from __future__ import annotations

import math
import time
from typing import Optional

from .providers.base import ErrorKind, ProviderError

_FIRST_MODEL_SHARE = 2 / 3
_PROVIDER_SHARE = 1 / 2
_MIN_CALL_S = 5.0
# Hanging up after less than this says more about our clock than about the
# provider's health, so it doesn't count against it.
_FAIR_WAIT_S = 30.0


class Deadline:
    def __init__(self, total_s: float, started: Optional[float] = None):
        """``total_s`` <= 0 means no limit. ``started`` is time.monotonic()."""
        self.total_s = total_s
        started = time.monotonic() if started is None else started
        self.at = started + total_s if total_s > 0 else math.inf
        self.min_call_s = min(_MIN_CALL_S, total_s / 4) if total_s > 0 else 0.0

    def too_late(self, at: Optional[float] = None) -> bool:
        """Not enough time before ``at`` (default: the end) for another call."""
        return (self.at if at is None else at) - time.monotonic() < self.min_call_s

    def for_provider(self, others_left: bool) -> tuple[float, float]:
        """(first model must answer by, further models must answer by)."""
        if self.at == math.inf or not others_left:
            return self.at, self.at
        now = time.monotonic()
        left = max(0.0, self.at - now)
        return now + left * _FIRST_MODEL_SHARE, now + left * _PROVIDER_SHARE


def cut_error(provider: str, waited_s: float) -> ProviderError:
    """The error for a call we hung up on after ``waited_s``."""
    if waited_s >= _FAIR_WAIT_S:
        return ProviderError(provider, f"timeout: no answer in {waited_s:.0f} s", kind=ErrorKind.NETWORK)
    return ProviderError(
        provider, f"stopped after {waited_s:.0f} s to keep the request within its time limit",
        kind=ErrorKind.DEADLINE,
    )


def out_of_time(err: ProviderError) -> ProviderError:
    """What to report when ``err`` can't be followed by the next model for
    lack of time. A real failure stands; one that only concerned a model
    (its rate limit, retired...) must not quarantine the whole provider."""
    if not err.is_benign:
        return err
    return ProviderError(
        err.provider, f"no time left for its next model; last: {err.message}", kind=ErrorKind.DEADLINE,
    )
