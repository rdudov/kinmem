"""The replay clock: during a replay "now" is the time of the message or probe being processed."""

from __future__ import annotations

import contextvars
from datetime import date, datetime, timezone

NOW: contextvars.ContextVar[datetime | None] = contextvars.ContextVar("bench_now", default=None)


def now() -> datetime:
    """The replay time when one is set, else the wall clock (UTC)."""
    return NOW.get() or datetime.now(timezone.utc)


def today() -> date:
    """Passed to kinmem as `today`, so its prompts date the conversation, not the run."""
    return now().date()
