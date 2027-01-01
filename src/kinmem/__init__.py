"""Conversation memory: write a profile from compressed conversation, read it back for one reply.

Write: recent window -> L1 summaries -> queued batches -> profile writer (row selection,
handles, apply_edits) -> eviction into the archive. Read: raw-history note from search hits
plus cards and stories chosen by a model, rendered into one context block with receipts.
Reply context (ContextAssembler): recent window, newest summaries, search of the user's own
conversation and the memory block, in one call. Initial load (ProfileBootstrap): a first
profile from a long history already in the log.
"""

from .assembly import ContextAssembler, ReplyContext
from .bootstrap import BootstrapPlan, BootstrapSettings, ProfileBootstrap
from .contracts import (MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, BatchQueue, ContextSettings, ContextSource,
                        ConversationLog, MemorySettings, ModelCall, ModelFailure, ModelGateway, ModelReply, ProfileConflict,
                        ProfileWriteRefused, QueueState, RecoveryPause, RecoveryQueue,
                        ProfileStore, SearchableLog, TurnNotLogged, WindowSettings)
from .l1 import ContextCompressor
from .profile_updates import ProfileWriterPrompt
from .recovery import BatchOutcome, DrainResult
from .sqlite_log import SQLiteConversationLog
from .sqlite_store import SQLiteProfileStore
from .synthesis import (EvictionPlanUnavailable, MemorySynthesisResult, ProfileCapacityError, QueryMemoryStores,
                        QueryMemorySynthesizer)

__all__ = [
    "BatchOutcome", "BatchQueue", "BootstrapPlan", "BootstrapSettings", "ContextAssembler", "ContextCompressor", "ContextSettings", "ContextSource", "ConversationLog",
    "DrainResult", "EvictionPlanUnavailable", "MODEL_CLASSES", "MemorySettings", "MemorySynthesisResult", "ModelCall",
    "ModelFailure", "ModelGateway", "ModelReply", "ProfileBootstrap", "ProfileCapacityError", "ProfileConflict", "ProfileStore", "ProfileWriteRefused", "ProfileWriterPrompt", "QueryMemoryStores", "QueueState", "RecoveryPause", "RecoveryQueue",
    "QueryMemorySynthesizer", "READER", "ReplyContext", "SERVICE", "SQLiteConversationLog", "SQLiteProfileStore",
    "STRONG", "SearchableLog", "TurnNotLogged", "WRITER", "WindowSettings",
]
