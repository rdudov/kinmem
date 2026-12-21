"""The recent window: which raw turns stay verbatim, and the durable source of a live message."""

import hashlib
import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def source_id(user_id: str, assistant_id: str, message: Dict) -> Optional[int]:
    """Return the durable source available to context compression."""
    source = message.get('_memory_source', {})
    if (not source.get('search_only')
            and source.get('user_id') == str(user_id)
            and source.get('assistant_id') == assistant_id
            and source.get('sha256') == hashlib.sha256(message.get('content', '').encode()).hexdigest()):
        return source.get('id')
    return None


def filter_history_by_limits(history: List[Dict], available_chars: int = None, *,
                             min_pairs: int, max_pairs: int, max_chars: int) -> List[Dict]:
    """Keep whole exchanges in order, even if the minimum exceeds the character budget."""
    if available_chars is None:
        available_chars = max_chars
    start = len(history)
    pairs = total_chars = 0
    for index in range(len(history) - 1, -1, -1):
        if history[index].get("role") != "user":
            continue
        block_chars = sum(len(msg.get("content", "")) for msg in history[index:start])
        if pairs >= min_pairs and (total_chars + block_chars > available_chars or pairs >= max_pairs):
            break
        pairs += 1
        total_chars += block_chars
        start = index
    logger.debug("Kept %d messages (%d characters)", len(history) - start, total_chars)
    return history[start:]
