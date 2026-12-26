"""Results and per-run limits for processing a committed profile queue."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Callable, Literal

from .contracts import ModelCall, ModelFailure, ModelGateway, ModelReply, QueueState, RecoveryPause


@dataclass(frozen=True)
class BatchOutcome:
    status: Literal["written", "acknowledged", "dropped", "deferred"]
    batch_id: int
    reason: str | None = None
    failures: int = 0
    recovered_space: bool = False


@dataclass(frozen=True)
class DrainResult:
    outcomes: tuple[BatchOutcome, ...]
    stop: Literal["empty", "no_ready", "busy", "deferred", "no_progress", "batch_limit", "call_limit", "time_limit"]
    calls: int
    queue: QueueState


class _LimitReached(Exception):
    def __init__(self, stop: Literal["call_limit", "time_limit"]):
        self.stop = stop


class _DependencyUnavailable(Exception):
    def __init__(self, failure: ModelFailure):
        self.failure = failure


class _WriteCalls:
    def __init__(self, gateway: ModelGateway, max_calls: int | None, max_seconds: float | None,
                 monotonic: Callable[[], float]):
        self.gateway = gateway
        self.max_calls = max_calls
        self.monotonic = monotonic
        self.deadline = monotonic() + max_seconds if max_seconds is not None else None
        self.calls = 0
        self.failures: dict[str, ModelFailure] = {}

    def check_time(self) -> None:
        if self.deadline is not None and self.monotonic() >= self.deadline:
            raise _LimitReached("time_limit")

    def require_calls(self, count: int) -> None:
        if self.max_calls is not None and self.calls + count > self.max_calls:
            raise _LimitReached("call_limit")

    async def complete(self, call: ModelCall) -> ModelReply:
        self.check_time()
        if call.model_class in self.failures:
            raise _DependencyUnavailable(self.failures[call.model_class])
        self.require_calls(1)
        self.calls += 1
        remaining = self.deadline - self.monotonic() if self.deadline is not None else None
        limit = asyncio.timeout(remaining)
        try:
            async with limit:
                reply = await self.gateway.complete(call)
        except TimeoutError as exc:
            if limit.expired():
                raise _LimitReached("time_limit") from exc
            reply = ModelReply("", failure=ModelFailure("provider_timeout"))
        self.check_time()
        if reply.failure is not None:
            self.failures[call.model_class] = reply.failure
            raise _DependencyUnavailable(reply.failure)
        return reply


def _next_pause(kind, reason, now, prior, *, retry_after=None, free_bytes=None, candidates=None) -> RecoveryPause:
    slow = reason in {"provider_auth", "provider_billing", "provider_config"}
    if slow:
        base, ceiling = 1800, 7200
    elif kind == "service":
        base, ceiling = 60, 900
    else:
        base, ceiling = 300, 3600
    same_pause = prior is not None and prior.kind == kind
    checks = prior.checks + 1 if same_pause else 0
    delay = min(ceiling, base * 2 ** min(checks, 8))
    if retry_after is not None and math.isfinite(retry_after):
        delay = max(delay, retry_after)
    return RecoveryPause(kind, reason, now + delay, prior.started_at if same_pause else now,
                         checks, free_bytes, candidates)
