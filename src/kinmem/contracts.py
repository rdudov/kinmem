"""What the memory library needs from its host: models, the conversation log, profile storage, settings, time.

Nothing here reads the host's environment. The host builds these objects and passes them in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Optional, Protocol

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

# Model classes the library asks for. The host maps each class to a concrete model and provider.
SERVICE = "service"      # memory and archive selection: short structured replies
WRITER = "writer"        # L1 summaries, profile edits, row selection, archive ranking and titles
READER = "reader"        # reads raw-history search hits and leaves a note
STRONG = "strong"        # history compaction

MODEL_CLASSES = frozenset({SERVICE, WRITER, READER, STRONG})


@dataclass(frozen=True)
class ModelCall:
    """One model request. `None` means "not passed": the host keeps its own default.

    `timeout` is enforced by the host: an expired call must come back as an empty reply.
    `json_schema`, when given, asks the host for structured output if its provider supports it.
    """

    purpose: str
    prompt: str
    model_class: str
    max_tokens: int
    system_prompt: Optional[str] = None
    temperature: Optional[float] = None
    user_id: Optional[str] = None
    json_schema: Optional[dict] = None
    timeout: Optional[float] = None


@dataclass(frozen=True)
class ModelReply:
    """The model's text and the host's id for the call (for analytics; may be None).

    Any provider failure, refusal or timeout is an empty `content`. A reply cut at
    max_tokens is returned as it is: the library treats unparsable text per purpose.
    """

    content: str
    llm_call_id: Optional[int] = None


class ModelGateway(Protocol):
    async def complete(self, call: ModelCall) -> ModelReply:
        """Run one call. Convert provider errors to empty replies."""


# ---------------------------------------------------------------------------
# The conversation log (host storage: messages, L1 summaries, the batch queue)
# ---------------------------------------------------------------------------

class BatchQueue(Protocol):
    """Queue of committed L1 batches waiting for the profile writer.

    A batch holds the IDs of its `new` and `previous` messages, not copies. Rows are read
    from the log when the batch is processed.
    """

    def next_query_memory_batch(self, user_id: str):
        """Return (batch, {"new": rows, "previous": rows}) for the ready FIFO head, or None.

        The batch carries `id` and a stable unique `token`. Rows are read from the log now,
        in queued order, with `id`, `timestamp`, `role`, `content`, `memory_context_only` and
        `reply_to`; a deleted message is None. Return None while the head is deferred.
        """

    def defer_query_memory_batch(self, user_id: str, token: str, *, count_failure: bool = True) -> None:
        """Request a deferral. The host owns retries and any terminal policy.

        Count a failure only when count_failure is true.
        """

    def finish_query_memory_batch(self, user_id: str, batch, rows, publish: Callable[[], None]) -> bool:
        """In one transaction: check, publish, drop the batch.

        Proceed only if `batch` is still the head and reading its rows again gives exactly
        `rows`; otherwise write nothing and return False. Then run `publish`, which writes the
        profile through the ProfileStore on the same transaction, delete the batch, commit and
        return True. If `publish` raises, roll back and let the exception propagate.
        """


class ConversationLog(BatchQueue, Protocol):
    """What L1 compression needs from the host's message store."""

    assistant_id: str

    def get_messages_without_aggregate(self, user_id: str) -> list[dict]: ...

    def get_latest_l1_aggregate(self, user_id: str) -> Optional[dict]: ...

    def get_messages_by_aggregate_id(self, aggregate_id: int) -> list[dict]: ...

    def save_l1_batch(self, user_id: str, content: str, new_messages: list[dict], latest, extend: bool, *,
                      update_memory: bool, previous_originals: list[dict]) -> Optional[int]:
        """Atomically store the summary, mark its originals and queue any requested update.

        The queued batch keeps the IDs of new_messages and previous_originals.
        Roll back if another worker has already aggregated any new message.
        """


# ---------------------------------------------------------------------------
# Profiles (host storage)
# ---------------------------------------------------------------------------

class ProfileConflict(Exception):
    """The stored profile changed since it was loaded. The library prepares the update again."""


class ProfileStore(Protocol):
    """Profiles and their archive for one assistant. A profile is keyed by (assistant_id, user_id).

    Profiles, archived topics and compacted events are JSON objects. A write runs inside
    the host transaction that is open on the store's connection, if any, and is atomic on
    its own otherwise. `kinmem.SQLiteProfileStore` is the reference implementation.
    """

    assistant_id: str

    def load_profile(self, user_id: str) -> Optional[tuple[dict, int]]:
        """Return (profile, version), or None if the user has no profile."""

    def save_profile(self, user_id: str, profile: dict, version: int, *, topics: dict[str, dict] | None = None,
                     compacted: list[dict] | None = None) -> None:
        """Replace the profile if its version is still `version` and increase the version.

        Otherwise raise ProfileConflict and write nothing. In the same write add the new
        archive `topics` (topic ID -> topic) and append the `compacted` events. A topic ID
        that already holds a different topic raises ValueError.
        """

    def load_topics(self, user_id: str, topic_ids: list[str]) -> dict[str, dict]:
        """Return the user's archived topics with these IDs. Missing IDs are left out."""


class ContextSource(Protocol):
    """The host's live conversation."""

    def get_conversation_history(self, user_id: str, *, before_message: Optional[dict] = None) -> list[dict]: ...

    def context_window(self, user_id: str, current_message: str, history: list[dict]) -> tuple[list[dict], str]:
        """Return the visible recent messages and the host's summary of older turns."""


# ---------------------------------------------------------------------------
# Settings, time, diagnostics
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MemorySettings:
    """Host-chosen knobs of the profile and the reader.

    Limits that are part of the mechanism (180 000 bytes, 25 selected rows, 12 000 writer
    tokens, 60/120 s) stay class constants of QueryMemorySynthesizer.
    """

    # Budget of the raw-history note input, in estimated tokens.
    raw_history_input_tokens: int = 100_000
    # The writer's row-selection call (memory_profile_select). Off (default, as measured): the
    # writer sees the whole profile.
    profile_row_selection: bool = False


@dataclass(frozen=True)
class WindowSettings:
    """Recent-window limits."""

    min_pairs: int = 8
    max_pairs: int = 15
    max_chars: int = 20_000


Today = Callable[[], date]
EventSink = Callable[..., Any]   # (component, event, **fields)


def no_events(*_args, **_fields) -> None:
    return None
