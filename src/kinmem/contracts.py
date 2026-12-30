"""What the memory library needs from its host: models, the conversation log, profile storage, settings, time.

Nothing here reads the host's environment. The host builds these objects and passes them in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Literal, Optional, Protocol, runtime_checkable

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

    `timeout` is enforced by the host. An expired call can carry a ModelFailure.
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
class ModelFailure:
    """A confirmed dependency failure. Use stable codes without response bodies or credentials."""

    reason: Literal["provider_timeout", "provider_network", "provider_rate_limit",
                    "provider_unavailable", "provider_auth", "provider_billing", "provider_config"]
    retry_after: float | None = None  # seconds from the response, if the provider supplied it


@dataclass(frozen=True)
class ModelReply:
    """Text and optional analytics ID. Failure and truncation metadata are additive.

    Legacy gateways can still return empty content. A truncated reply retains its text
    for consumers that can use it; the profile writer requires a complete response.
    """

    content: str
    llm_call_id: Optional[int] = None
    failure: ModelFailure | None = None
    truncated: bool = False
    verified_profile_write: bool = False  # The host will recheck the live receipt at publication.


class ModelGateway(Protocol):
    async def complete(self, call: ModelCall) -> ModelReply:
        """Run one call and propagate cancellation. Preserve confirmed dependency failures."""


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

        The batch carries `id`, a stable unique `token` and its counted `failures`. Rows are read from the log now,
        in queued order, with `id`, `timestamp`, `role`, `content`, `memory_context_only` and
        `reply_to`; a deleted message is None. Return None while the head is deferred.
        """

    def defer_query_memory_batch(self, user_id: str, token: str, *, count_failure: bool = True) -> None:
        """Make the head not ready until the host's retry time; add 1 to its `failures` if count_failure.

        The host stores only `failures` and the retry time. The library decides when a
        batch is given up: it then acknowledges it through finish_query_memory_batch
        with a `publish` that writes nothing.
        """

    def finish_query_memory_batch(self, user_id: str, batch, rows, publish: Callable[[], None]) -> bool:
        """In one transaction: check, publish, drop the batch.

        Proceed only if `batch` is still the head and reading its rows again gives exactly
        `rows`; otherwise write nothing and return False. Then run `publish`, which writes the
        profile through the ProfileStore on the same transaction, delete the batch, commit and
        return True. If `publish` raises, roll back and let the exception propagate.
        """


@dataclass(frozen=True)
class RecoveryPause:
    """Profile-level pause. It can outlive the head that caused it."""

    kind: Literal["service", "capacity", "host", "interrupted"]
    reason: str
    retry_at: float
    started_at: float
    checks: int = 0
    free_bytes: int | None = None
    candidates: str | None = None


@dataclass(frozen=True)
class QueueState:
    """FIFO status without reading queued message text."""

    pending: int | None
    head_id: int | None = None
    head_retry_at: float | None = None
    pause: RecoveryPause | None = None

    @property
    def retry_at(self) -> float | None:
        if self.pending == 0:
            return None
        return max((at for at in (self.head_retry_at, self.pause.retry_at if self.pause else None)
                    if at is not None), default=None)


@runtime_checkable
class RecoveryQueue(BatchQueue, Protocol):
    """Optional durable recovery extension. All times use the host's epoch clock."""

    def query_memory_queue(self, user_id: str) -> QueueState:
        """Read total backlog, FIFO head and profile pause together."""

    def transition_query_memory_batch(
        self, user_id: str, queued: tuple[dict, dict] | None, *,
        expected_pause: RecoveryPause | None, pause: RecoveryPause | None,
        count_failure: bool = False, drop: bool = False, check: Callable[[], None] | None = None,
    ) -> bool:
        """Atomically compare pause, head and sources, then defer or acknowledge unwritten.

        With no queued snapshot, only compare and update the pause. With a queued snapshot
        and no new pause, use the normal retry delay unless dropping. A successful ordinary
        finish must clear the pause in the same transaction as the acknowledgment.
        Run `check`, when supplied, after comparison and before any change.
        """


class ProfileWriteRefused(Exception):
    """A host declined publication inside its transaction. Its policy stays with the host."""


class TurnNotLogged(ValueError):
    """A message passed to `compress_context_background` is not the row of the log it names.

    `reason` is `no_id` (no valid `_memory_source` of this user and assistant), `no_row` (no
    row with that id) or `text_differs` (the row holds another text); `index` is the message's
    position in the turn, `message_id` its id (None for `no_id`).
    """

    def __init__(self, reason: str, index: int, message_id: Optional[int] = None):
        super().__init__(f"turn message {index}: {reason}" + (f" (id {message_id})" if message_id is not None else "")
                         + "; store the turn in the log before the call and pass each message with its _memory_source")
        self.reason, self.index, self.message_id = reason, index, message_id


class ConversationLog(BatchQueue, Protocol):
    """What L1 compression needs from the host's message store."""

    assistant_id: str

    def get_messages_without_aggregate(self, user_id: str) -> list[dict]: ...

    def get_messages_by_ids(self, user_id: str, ids: list[int]) -> list[dict]:
        """The user's rows with these ids, summarized or not, in any order; an unknown id is left out."""

    def get_latest_l1_aggregate(self, user_id: str) -> Optional[dict]: ...

    def get_messages_by_aggregate_id(self, aggregate_id: int) -> list[dict]: ...

    def save_l1_batch(self, user_id: str, content: str, new_messages: list[dict], latest, extend: bool, *,
                      update_memory: bool, previous_originals: list[dict]) -> Optional[int]:
        """Atomically store the summary, mark its originals and queue any requested update.

        The queued batch keeps the IDs of new_messages and previous_originals.
        Roll back if another worker has already aggregated any new message.
        """


class SearchableLog(ConversationLog, Protocol):
    """What `kinmem.ContextAssembler` needs beyond L1 compression: summaries to show, search, a keyword index.

    Rows carry `id`, `timestamp` (ISO text), `role`, `content` and `memory_context_only`, and
    only ever belong to this user and this log's assistant. `kinmem.SQLiteConversationLog` is
    the reference implementation; a host with its own message table implements these on it.
    """

    def get_l1_aggregates(self, user_id: str, limit: int) -> list[dict]:
        """The user's newest `limit` L1 summaries, newest first, each with `id` and `content`."""

    def search_messages(self, user_id: str, terms: list[str]) -> list[dict]:
        """Every message of the user whose `content` or keyword index contains one of `terms`.

        `terms` are casefolded; compare with the casefolded text (`str.casefold`). Rows add
        `keywords`, the stored index text. Returning more rows is allowed (an FTS prefilter, say):
        Kinmem checks each phrase itself, so missing a match is the only error.
        """

    def get_recent_messages(self, user_id: str, limit: int) -> list[dict]:
        """The user's latest `limit` messages by (`timestamp`, `id`), newest first."""

    def get_messages_before(self, user_id: str, message_id: int, limit: int) -> list[dict]:
        """The user's `limit` messages stored before `message_id` (smaller `id`), summarized or not, newest first.

        The conversation the message followed when it was stored: what its search phrases are picked from.
        """

    def save_message_keywords(self, user_id: str, message_id: int, keywords: str) -> None:
        """Store `keywords` as the keyword index of the user's message `message_id` (replace any earlier)."""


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
        """Return (profile, version), or None if the user has no profile.

        The version changes on every write and is never given to the same user twice, also
        after the profile is deleted and created again: the library reuses a loaded profile
        while its version is unchanged.
        """

    def save_profile(self, user_id: str, profile: dict, version: int, *, topics: dict[str, dict] | None = None,
                     compacted: list[dict] | None = None) -> None:
        """Replace the profile if its version is still `version` and give it a new version.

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
    # Counted failures after which a queued batch is dropped unwritten (event "memory.profile"/"dropped").
    max_failures: int = 3


@dataclass(frozen=True)
class ContextSettings:
    """How `kinmem.ContextAssembler` builds the reply context. Defaults are the measured `ours`."""

    # Newest L1 summaries shown above the recent window.
    summaries: int = 5
    # Latest messages the reader gets beside the search hits (only when there are search phrases).
    recent_messages: int = 60
    # Store each user message's search phrases as its keyword index, so later searches match them.
    # Off: nothing is stored and `index_message` calls no model.
    index_keywords: bool = True


@dataclass(frozen=True)
class WindowSettings:
    """Recent-window limits."""

    min_pairs: int = 8
    max_pairs: int = 15
    max_chars: int = 20_000


Today = Callable[[], date]
EventSink = Callable[..., Any]   # (component, event, **fields)

# Why a queued batch was not written: the `reason` of the "memory.profile" events
# "deferred" and "dropped" and of their log lines. An invalid edit list is reported as
# f"{INVALID_EDIT}:{check}" with a check from kinmem.profile_updates.INVALID_EDIT_CHECKS.
EMPTY_REPLY = "empty_reply"                              # the writer returned nothing
UNPARSABLE = "unparsable"                                # the writer's reply is not one JSON object
INVALID_EDIT = "invalid_edit"                            # an edit failed validation
ARCHIVE_LOOKUP_FAILED = "archive_lookup_failed"          # archive topic lookup or read failed
ARCHIVE_OVERLAP = "archive_overlap"                      # a restored topic repeats active rows
PROFILE_CAPACITY = "profile_capacity"                    # the update does not fit the active profile
EVICTION_PLAN_UNAVAILABLE = "eviction_plan_unavailable"  # space was needed and planning failed
PROFILE_UNAVAILABLE = "profile_unavailable"              # the stored profile could not be loaded
UNEXPECTED_ERROR = "unexpected_error"                    # any other exception (class name is logged)
# Only for "dropped": the head already had max_failures counted failures when it was taken
# (for example after max_failures was lowered), so it is dropped without another attempt.
# The host does not keep reasons, so the reason of its last failure is unknown.
FAILURES_EXHAUSTED = "failures_exhausted"
# Not counted as failures: the batch is prepared again on fresh data.
CONFLICT = "conflict"                                    # another writer changed the profile (version check)
QUEUE_CHANGED = "queue_changed"                          # the head moved or a source message changed


def no_events(*_args, **_fields) -> None:
    return None
