"""One POST per model call, with shared failure and truncation metadata."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Optional

import aiohttp

from ..contracts import EventSink, ModelCall, ModelFailure, ModelReply, no_events

logger = logging.getLogger("kinmem.providers")

# Used when a call has no timeout of its own. The external measured stand used 180 s.
DEFAULT_TIMEOUT = 180.0


@dataclass(frozen=True)
class Route:
    """Where one model class goes.

    `reasoning` is the provider's reasoning level for every call of the class ("minimal",
    "low", "medium", "high", ...; "none" turns reasoning off where the provider allows it).
    None sends nothing and leaves the provider's default, which is often high.
    `reserve_tokens` is added to the call's `max_tokens`: these providers count reasoning
    inside the output limit, so a budget sized for the answer alone can be spent entirely
    on reasoning and come back empty.
    """

    provider: str
    model: str
    reasoning: Optional[str] = None
    reserve_tokens: int = 0


@dataclass(frozen=True)
class Answer:
    """What the provider said, before it becomes a ModelReply."""

    text: str
    finish_reason: Optional[str]
    usage: dict
    # Set when the provider declined or failed inside a 200 response; the text is discarded.
    refused: Optional[str] = None
    error_status: int | None = None


class ProviderHTTPError(Exception):
    def __init__(self, status: int, retry_after: str | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.retry_after = retry_after


def _retry_seconds(value: str | None) -> float | None:
    if value is None:
        return None
    if value.isascii() and value.isdecimal():
        try:
            return float(int(value))
        except (OverflowError, ValueError):
            return None
    try:
        retry = parsedate_to_datetime(value)
        if retry.tzinfo is not None:
            return max(0.0, retry.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _http_failure(status: int | None, retry_after: str | None = None) -> ModelFailure | None:
    if status in (401, 403):
        return ModelFailure("provider_auth")
    if status == 402:
        return ModelFailure("provider_billing")
    if status in (400, 404, 405, 422):
        return ModelFailure("provider_config")
    if status == 429:
        return ModelFailure("provider_rate_limit", _retry_seconds(retry_after))
    if status in (408, 504):
        return ModelFailure("provider_timeout", _retry_seconds(retry_after))
    if status is not None and 500 <= status < 600:
        return ModelFailure("provider_unavailable", _retry_seconds(retry_after))
    return None


def _failure(exc: Exception) -> ModelFailure | None:
    if isinstance(exc, TimeoutError):
        return ModelFailure("provider_timeout")
    if isinstance(exc, (ProviderHTTPError, aiohttp.ClientResponseError)):
        return _http_failure(exc.status, getattr(exc, "retry_after", None))
    if isinstance(exc, aiohttp.InvalidURL):
        return ModelFailure("provider_config")
    if isinstance(exc, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, OSError)):
        return ModelFailure("provider_network")
    return None


class Adapter:
    """Base of the provider adapters. Subclasses set `name`, `base_url`, `stop` and `length`."""

    name = ""
    base_url = ""
    stop: frozenset = frozenset()     # finish reasons of a complete answer
    length = ""                       # finish reason of an answer cut at the token limit

    def __init__(self, api_key: str, *, base_url: Optional[str] = None,
                 session: Optional[aiohttp.ClientSession] = None,
                 default_timeout: float = DEFAULT_TIMEOUT, events: EventSink = no_events):
        if not api_key:
            raise ValueError(f"{self.name}: empty API key")
        self.api_key = api_key
        self.base_url = (base_url or self.base_url).rstrip("/")
        # A host-owned session is reused and never closed here; without one each call opens its own.
        self.session = session
        self.default_timeout = default_timeout
        self.events = events

    # -- provider specifics -------------------------------------------------

    def url(self, route: Route) -> str:
        raise NotImplementedError

    def headers(self) -> dict:
        raise NotImplementedError

    def body(self, call: ModelCall, route: Route) -> dict:
        raise NotImplementedError

    def parse(self, body: dict) -> Answer:
        raise NotImplementedError

    # -- shared path --------------------------------------------------------

    async def complete(self, call: ModelCall, route: Route) -> ModelReply:
        started = time.monotonic()
        timeout = call.timeout or self.default_timeout
        try:
            async with asyncio.timeout(timeout):
                answer = self.parse(await self._post(self.url(route), self.body(call, route), timeout))
        except Exception as exc:
            status = getattr(exc, "status", None)
            logger.warning("%s %s %s failed: %s%s", self.name, route.model, call.purpose,
                           type(exc).__name__, f" (HTTP {status})" if status else "")
            failure = _failure(exc)
            self._report(call, route, started, "failed", error=type(exc).__name__, http_status=status,
                         reason=failure.reason if failure else None)
            return ModelReply("", failure=failure)
        if answer.refused:
            logger.warning("%s %s %s returned no answer: %s", self.name, route.model, call.purpose, answer.refused)
            self._report(call, route, started, "refused", answer=answer)
            return ModelReply("", failure=_http_failure(answer.error_status))
        if answer.finish_reason == self.length:
            # An empty cut reply means reasoning used the whole budget: raise reserve_tokens.
            outcome = "truncated" if answer.text else "reasoning_exhausted"
            logger.warning("%s %s %s hit the token limit (%s, max_tokens=%d)", self.name, route.model,
                           call.purpose, outcome, call.max_tokens + route.reserve_tokens)
        elif answer.finish_reason is None or answer.finish_reason in self.stop:
            outcome = "ok" if answer.text else "empty"
            logger.info("%s %s %s finish_reason=%s", self.name, route.model, call.purpose, answer.finish_reason)
        else:
            # Any other stop (content filter, provider abort, ...) is not a usable answer.
            logger.warning("%s %s %s stopped with %s", self.name, route.model, call.purpose, answer.finish_reason)
            self._report(call, route, started, "refused", answer=answer)
            return ModelReply("")
        self._report(call, route, started, outcome, answer=answer)
        return ModelReply(answer.text, truncated=answer.finish_reason == self.length)

    async def _post(self, url: str, payload: dict, timeout: float) -> dict:
        if self.session is not None:
            return await self._send(self.session, url, payload, timeout)
        async with aiohttp.ClientSession() as session:
            return await self._send(session, url, payload, timeout)

    async def _send(self, session, url, payload, timeout):
        async with session.post(url, json=payload, headers=self.headers(),
                                timeout=aiohttp.ClientTimeout(total=timeout)) as response:
            if response.status >= 400:
                raise ProviderHTTPError(response.status, response.headers.get("Retry-After"))
            body = await response.json(content_type=None)
        if not isinstance(body, dict):
            raise ValueError("response body is not a JSON object")
        return body

    def _report(self, call, route, started, outcome, *, answer=None, **fields):
        """One ("kinmem.providers", "call") event per call: route, outcome, finish reason, usage."""
        try:
            self.events("kinmem.providers", "call", provider=self.name, model=route.model,
                        reasoning=route.reasoning, purpose=call.purpose, model_class=call.model_class,
                        user_id=call.user_id, outcome=outcome,
                        max_tokens=call.max_tokens + route.reserve_tokens,
                        finish_reason=answer.finish_reason if answer else None,
                        refused=answer.refused if answer else None,
                        usage=answer.usage if answer else {},
                        latency_ms=int((time.monotonic() - started) * 1000), **fields)
        except Exception:
            logger.exception("Provider event handler failed")


def chat_messages(call: ModelCall) -> list[dict]:
    """System and user messages in the Chat Completions format."""
    messages = [{"role": "system", "content": call.system_prompt}] if call.system_prompt else []
    return messages + [{"role": "user", "content": call.prompt}]


def first_choice(body: dict) -> tuple[dict, dict]:
    """The first Chat Completions choice and its message; ValueError when there is none."""
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("no choices")
    message = choices[0].get("message")
    return choices[0], message if isinstance(message, dict) else {}
