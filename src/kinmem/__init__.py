"""Conversation memory: write a profile from compressed conversation, read it back for one reply.

Write: recent window -> L1 summaries -> queued batches -> profile writer (row selection,
handles, apply_edits) -> eviction into the archive. Read: raw-history note from search hits
plus cards and stories chosen by a model, rendered into one context block with receipts.
"""

from .contracts import (MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, BatchQueue, ContextSource,
                        ConversationLog, MemorySettings, ModelCall, ModelGateway, ModelReply, ProfileConflict,
                        ProfileStore, WindowSettings)
from .l1 import ContextCompressor
from .sqlite_store import SQLiteProfileStore
from .synthesis import (EvictionPlanUnavailable, MemorySynthesisResult, ProfileCapacityError, QueryMemoryStores,
                        QueryMemorySynthesizer)

__all__ = [
    "BatchQueue", "ContextCompressor", "ContextSource", "ConversationLog", "EvictionPlanUnavailable",
    "MODEL_CLASSES", "MemorySettings", "MemorySynthesisResult", "ModelCall", "ModelGateway",
    "ModelReply", "ProfileCapacityError", "ProfileConflict", "ProfileStore", "QueryMemoryStores",
    "QueryMemorySynthesizer", "READER", "SERVICE", "SQLiteProfileStore", "STRONG", "WRITER", "WindowSettings",
]
