"""Conversation memory: write a profile from compressed conversation, read it back for one reply.

Write: recent window -> L1 summaries -> queued batches -> profile writer (row selection,
handles, apply_edits) -> eviction into the archive. Read: raw-history note from search hits
plus cards and stories chosen by a model, rendered into one context block with receipts.
Reply context (ContextAssembler): recent window, newest summaries, search of the user's own
conversation and the memory block, in one call.
"""

from .assembly import ContextAssembler, ReplyContext
from .contracts import (MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, BatchQueue, ContextSettings, ContextSource,
                        ConversationLog, MemorySettings, ModelCall, ModelGateway, ModelReply, ProfileConflict,
                        ProfileStore, SearchableLog, WindowSettings)
from .l1 import ContextCompressor
from .sqlite_log import SQLiteConversationLog
from .sqlite_store import SQLiteProfileStore
from .synthesis import (EvictionPlanUnavailable, MemorySynthesisResult, ProfileCapacityError, QueryMemoryStores,
                        QueryMemorySynthesizer)

__all__ = [
    "BatchQueue", "ContextAssembler", "ContextCompressor", "ContextSettings", "ContextSource", "ConversationLog",
    "EvictionPlanUnavailable", "MODEL_CLASSES", "MemorySettings", "MemorySynthesisResult", "ModelCall",
    "ModelGateway", "ModelReply", "ProfileCapacityError", "ProfileConflict", "ProfileStore", "QueryMemoryStores",
    "QueryMemorySynthesizer", "READER", "ReplyContext", "SERVICE", "SQLiteConversationLog", "SQLiteProfileStore",
    "STRONG", "SearchableLog", "WRITER", "WindowSettings",
]
