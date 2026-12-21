"""What the memory library needs from its host: models, the conversation log, settings, time.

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
SERVICE = "service"      # host's cheap default service model
WRITER = "writer"        # profile writer, row selection, L1, eviction
READER = "reader"        # reads raw-history search hits and leaves a note
STRONG = "strong"        # history compaction
L1_LEGACY = "l1_legacy"  # L1 compression when the writer is off

MODEL_CLASSES = frozenset({SERVICE, WRITER, READER, STRONG, L1_LEGACY})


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
    """Queue of committed L1 batches waiting for the profile writer."""

    def next_query_memory_batch(self, user_id: str, *, published_token: str | None = None):
        """Return (batch, {"new": rows, "previous": rows}) for the FIFO head only.

        Return None while it is deferred. A matching published_token permits
        acknowledgment of an already published head without replaying its edits.
        """

    def defer_query_memory_batch(self, user_id: str, token: str, *, count_failure: bool = True) -> None:
        """Request a deferral. The host owns retries and any terminal policy.

        Count a failure only when count_failure is true.
        """

    def finish_query_memory_batch(self, user_id: str, batch, rows, publish: Callable[[], None], *,
                                  published_token: str | None = None) -> None:
        """Run `publish` and drop the batch in one transaction, if it is still the head."""


class ConversationLog(BatchQueue, Protocol):
    """What L1 compression needs from the host's message store."""

    assistant_id: str

    def get_messages_without_aggregate(self, user_id: str) -> list[dict]: ...

    def get_latest_l1_aggregate(self, user_id: str) -> Optional[dict]: ...

    def get_messages_by_aggregate_id(self, aggregate_id: int) -> list[dict]: ...

    def save_l1_batch(self, user_id: str, content: str, new_messages: list[dict], latest, extend: bool, *,
                      update_memory: bool, previous_originals: list[dict]) -> Optional[int]:
        """Atomically store the summary, mark its originals and queue any requested update.

        Roll back if another worker has already aggregated any new message.
        """


class ContextSource(Protocol):
    """The host's live conversation."""

    def get_conversation_history(self, user_id: str, *, before_message: Optional[dict] = None) -> list[dict]: ...

    def context_window(self, user_id: str, current_message: str, history: list[dict]) -> tuple[list[dict], str]: ...

    def _format_messages_with_timestamps(self, messages: list[dict]) -> list[dict]: ...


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
    # The writer's row-selection call (memory_profile_select). Off (default): the writer sees the
    # whole profile.
    profile_row_selection: bool = False
    # True: the READER model with its long prompt reads the search hits; False: the SERVICE model
    # with the short prompt.
    raw_history_reader: bool = False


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
