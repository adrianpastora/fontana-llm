"""One slow request must not hold up others, nor itself for minutes; and a
model with a per-minute output allowance is skipped before it answers 429."""
from __future__ import annotations

import asyncio
import time

import pytest
from sqlalchemy import func, select, update

from app.db.models import AppConfigRow, ProviderStatsRow, RateEventRow, UsageEventRow
from app.output_limits import OutputLimits
from app.providers import catalog
from app.providers.base import ErrorKind, ProviderError, ProviderResponse, StreamChunk
from app.repositories import ConfigRepository, ProviderConfigDTO, RateRepository
from app.routers._common import status_for_kind

from .test_provider_failover import (  # noqa: F401 - orch is a fixture
    GROQ_CHAIN, _Provider, _repos, _req, _setup_groq, orch,
)


class _Slow(_Provider):
    """Sleeps ``delays[model]`` (or ``delay``) before behaving as _Provider."""

    def __init__(self, name, delay=0.0, delays=None, errors=None, tokens=0, gap=0.0):
        super().__init__(name, errors)
        self.delay, self.delays, self.tokens, self.gap = delay, delays or {}, tokens, gap
        self.started = asyncio.Event()

    async def complete(self, messages, *, model, **kw):
        self.started.set()
        await asyncio.sleep(self.delays.get(model, self.delay))
        resp = await super().complete(messages, model=model, **kw)
        resp.completion_tokens = self.tokens
        return resp

    async def stream(self, messages, *, model, **kw):
        self.started.set()
        self.called.append(model)
        yield StreamChunk(delta="", provider=self.name, model=model or "m")
        await asyncio.sleep(self.delays.get(model, self.delay))
        if model in self.errors:
            raise self.errors[model]
        for word in ("a", "b", "c"):
            yield StreamChunk(delta=word, provider=self.name, model=model or "m",
                              completion_tokens=self.tokens)
            await asyncio.sleep(self.gap)


async def _setup(session, orch, groq, backup, deadline=None):
    await _setup_groq(session, orch, {})
    fakes = {"groq": groq, "backup": backup}
    orch._build_provider = lambda dto: fakes.get(dto.name)
    if deadline is not None:
        await session.execute(update(AppConfigRow).values(request_deadline_s=deadline))
    await session.commit()


async def _drain(gen):
    return [c async for c in gen]


def _text(chunks):
    return "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)


def _call(orch, mode, session, req=None):
    req = req or _req()
    if mode == "chat":
        return orch.chat(req, **_repos(session))
    return _drain(orch.stream(req, **_repos(session)))


both = pytest.mark.parametrize("mode", ["chat", "stream"])


# ──────────────── requests don't block each other ────────────────


@both
async def test_slow_call_does_not_block_other_requests(session, sessionmaker, orch, mode):
    slow = _Slow("groq", delay=30)
    await _setup(session, orch, slow, _Slow("backup"))
    async with sessionmaker() as a, sessionmaker() as b:
        task = asyncio.create_task(_call(orch, mode, a))
        try:
            await asyncio.wait_for(slow.started.wait(), 5)
            token = await asyncio.wait_for(RateRepository(b).try_reserve(1, "groq", None, None), 3)
            assert token is not None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await b.rollback()


@both
async def test_refused_provider_is_not_blocked_by_the_fallback(session, sessionmaker, orch, mode):
    """Seen in production: Gemini over capacity for one request, which then
    kept every other request off Gemini until its fallbacks were done."""
    slow = _Slow("backup", delay=30)
    await _setup(session, orch, _Slow("groq"), slow)
    await RateRepository(session).try_reserve(1, "groq", None, None)
    await ConfigRepository(session).patch_provider("groq", rpm_limit=1)
    await session.commit()
    async with sessionmaker() as a, sessionmaker() as b:
        task = asyncio.create_task(_call(orch, mode, a))
        try:
            await asyncio.wait_for(slow.started.wait(), 5)
            token = await asyncio.wait_for(RateRepository(b).try_reserve(1, "groq", None, None), 3)
            assert token is not None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await b.rollback()


@both
async def test_cancelled_request_gives_its_reservation_back(session, sessionmaker, orch, mode):
    slow = _Slow("groq", delay=30)
    await _setup(session, orch, slow, _Slow("backup"))
    async with sessionmaker() as a:
        task = asyncio.create_task(_call(orch, mode, a))
        await asyncio.wait_for(slow.started.wait(), 5)
        assert await session.scalar(select(func.count()).select_from(RateEventRow)) == 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await a.rollback()  # what the router does
    assert await session.scalar(select(func.count()).select_from(RateEventRow)) == 0


@both
async def test_failures_are_kept_when_the_whole_request_fails(session, sessionmaker, orch, mode):
    auth = {m: ProviderError("x", "bad key", kind=ErrorKind.AUTH, status=401)
            for m in [*GROQ_CHAIN, None]}
    await _setup(session, orch, _Slow("groq", errors=auth), _Slow("backup", errors=auth))
    async with sessionmaker() as a:
        with pytest.raises(ProviderError):
            await _call(orch, mode, a)
        await a.rollback()  # what the router does
    assert await session.scalar(select(func.count()).select_from(UsageEventRow)) == 2
    until = (await session.execute(select(ProviderStatsRow.quarantined_until))).scalars().all()
    assert len(until) == 2 and min(until) > time.time()


# ──────────────── maximum time per request ────────────────


@both
async def test_request_gives_up_at_the_deadline(session, orch, mode):
    await _setup(session, orch, _Slow("groq", delay=30), _Slow("backup", delay=30), deadline=1.0)
    started = time.monotonic()
    with pytest.raises(ProviderError) as e:
        await _call(orch, mode, session)
    assert time.monotonic() - started < 2.5
    assert e.value.kind == ErrorKind.DEADLINE
    assert status_for_kind(e.value.kind) == 504


@both
async def test_slow_first_provider_leaves_time_for_the_next(session, orch, mode):
    backup = _Slow("backup")
    await _setup(session, orch, _Slow("groq", delay=30), backup, deadline=2.0)
    await _call(orch, mode, session)
    assert backup.called
    stats = (await session.execute(select(ProviderStatsRow).where(
        ProviderStatsRow.provider_name == "groq"))).scalar_one()
    # We hung up early: says nothing about the provider's health.
    assert stats.consecutive_failures == 0
    assert stats.quarantined_until == 0


@both
async def test_one_provider_cannot_spend_the_time_on_its_models(session, orch, mode):
    """Seen in production: four NVIDIA models took 169 s before moving on."""
    empty = ProviderError("groq", "empty", kind=ErrorKind.EMPTY_RESPONSE)
    groq = _Slow("groq", delay=1.0, errors={m: empty for m in GROQ_CHAIN})
    backup = _Slow("backup")
    await _setup(session, orch, groq, backup, deadline=4.8)
    started = time.monotonic()
    await _call(orch, mode, session)
    assert time.monotonic() - started < 3.4
    assert len(groq.called) == 2
    assert backup.called
    stats = (await session.execute(select(ProviderStatsRow).where(
        ProviderStatsRow.provider_name == "groq"))).scalar_one()
    assert stats.last_error_kind == "empty_response"  # its own failure still counts


@both
async def test_last_provider_may_use_all_the_time_left(session, orch, mode):
    groq = _Slow("groq", delay=1.0)
    await _setup(session, orch, groq, _Slow("backup"), deadline=1.3)
    req = _req().model_copy(update={"fallback": False})
    await _call(orch, mode, session, req)
    assert groq.called == [GROQ_CHAIN[0]]


async def test_a_stream_that_started_is_not_cut(session, orch):
    await _setup(session, orch, _Slow("groq", gap=0.5), _Slow("backup"), deadline=0.6)
    chunks = await _call(orch, "stream", session)
    assert _text(chunks) == "abc"


@both
async def test_zero_means_no_limit(session, orch, mode):
    await _setup(session, orch, _Slow("groq", delay=0.3), _Slow("backup"), deadline=0)
    await _call(orch, mode, session)


async def test_default_deadline_is_90_seconds(session):
    assert (await ConfigRepository(session).get_app_config()).request_deadline_s == 90.0


# ──────────────── output tokens per minute (Groq) ────────────────


OTPM = (
    "Rate limit reached for model `qwen/qwen3.8-27b` in organization `org` service tier "
    "`on_demand` on output tokens per minute (OTPM): Limit 1000, Used 998, Requested 530. "
    "Please try again in 31.68s."
)
KEY = (1, "groq", "m")


def test_limit_is_learned_from_the_error_and_refills():
    lim = OutputLimits()
    lim.learn(KEY, OTPM, now=0.0)
    lim.spent(KEY, 530, now=0.0)          # typical answer size
    assert not lim.fits(KEY, None, now=40.0)
    assert lim.fits(KEY, None, now=70.0)
    assert lim.fits(KEY, 10, now=40.0)    # a short answer does fit


def test_unknown_limit_never_blocks():
    lim = OutputLimits()
    lim.spent(KEY, 50_000, now=0.0)
    lim.learn(KEY, "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7999, Requested 90", now=0.0)
    assert lim.fits(KEY, None, now=0.0)


def test_answers_bigger_than_the_limit_wait_for_a_full_refill_only():
    lim = OutputLimits()
    lim.learn(KEY, OTPM, now=0.0)
    lim.spent(KEY, 5_000, now=0.0)
    assert not lim.fits(KEY, None, now=60.0)
    assert lim.fits(KEY, None, now=400.0)


def test_limit_is_forgotten_after_a_day():
    lim = OutputLimits()
    lim.learn(KEY, OTPM, now=0.0)
    lim.spent(KEY, 900, now=86_401.0)
    assert lim.fits(KEY, None, now=86_401.0)


@both
async def test_model_out_of_output_tokens_is_skipped(session, orch, mode):
    groq = _Slow("groq", tokens=600)
    await _setup(session, orch, groq, _Slow("backup"))
    orch._output_limits.learn((1, "groq", GROQ_CHAIN[0]), OTPM.replace("998", "0"))
    await _call(orch, mode, session)
    await _call(orch, mode, session)
    assert groq.called == GROQ_CHAIN[:2]


@both
async def test_limit_is_learned_from_a_live_429(session, orch, mode):
    err = ProviderError("groq", OTPM, kind=ErrorKind.RATE_LIMITED, status=429, retry_after=32)
    groq = _Slow("groq", errors={GROQ_CHAIN[0]: err})
    await _setup(session, orch, groq, _Slow("backup"))
    await _call(orch, mode, session)
    assert groq.called == GROQ_CHAIN[:2]
    orch._output_limits.spent((1, "groq", GROQ_CHAIN[0]), 500)
    assert not orch._output_limits.fits((1, "groq", GROQ_CHAIN[0]), None)


async def test_explicit_model_is_always_tried(session, orch):
    groq = _Slow("groq", tokens=600)
    await _setup(session, orch, groq, _Slow("backup"))
    orch._output_limits.learn((1, "groq", GROQ_CHAIN[0]), OTPM)
    orch._output_limits.spent((1, "groq", GROQ_CHAIN[0]), 600)
    await orch.chat(_req().model_copy(update={"model": GROQ_CHAIN[0]}), **_repos(session))
    assert groq.called == [GROQ_CHAIN[0]]


async def test_provider_without_output_tokens_is_not_a_failure(session, orch):
    await _setup(session, orch, _Slow("groq"), _Slow("backup"))
    for m in GROQ_CHAIN:
        orch._output_limits.learn((1, "groq", m), OTPM)
        orch._output_limits.spent((1, "groq", m), 600)
    res = await orch.chat(_req(), **_repos(session))
    assert res.fallback_chain == ["backup"]
