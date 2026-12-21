"""L1 compression: old turns leave the recent window as dated summaries and queue a writer batch."""

import asyncio
import logging
from datetime import datetime
from weakref import WeakValueDictionary
from typing import Callable, Dict, List, Optional

from .compression_prompts import (
    LEVEL1_COMPRESS_SYSTEM_PROMPT,
    LEVEL1_COMPRESS_USER_PROMPT,
)
from .contracts import L1_LEGACY, WRITER, ConversationLog, ModelCall, ModelGateway, WindowSettings
from .text import PERSISTED_FILE_BLOCK, embedded_image_notice, redact_embedded_image_data
from .window import filter_history_by_limits, source_id

logger = logging.getLogger(__name__)


class ContextCompressor:
    """Compress old messages and queue profile updates."""

    def __init__(self, database_manager: ConversationLog,
                 gateway: ModelGateway, assistant_id: str, *, deepseek_l1: bool = False,
                 memory_stores=None, window: WindowSettings | Callable[[], WindowSettings] | None = None):
        self.database_manager = database_manager
        self.gateway = gateway
        self.assistant_id = assistant_id
        self.deepseek_l1 = deepseek_l1
        self.memory_stores = memory_stores
        # A callable so the host can keep reading its own live settings.
        self._window = window if callable(window) else (lambda: window or WindowSettings())

        self.L1_MESSAGES_THRESHOLD = 20  # Start a new summary above this limit.
        self.FILE_TRUNCATE_CHARS = 500
        self._locks = WeakValueDictionary()

    def _lock(self, user_id: str) -> asyncio.Lock:
        # A waiter keeps a strong reference; idle users need no registry entry.
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    def _pending_snapshot(self, user_id: str, history: List[Dict]) -> List[Dict]:
        """Keep older rows first, then use the conversation's own exchange order.

        An answer may finish after another turn. Its SQLite timestamp records
        completion, while the live context places it next to its question.
        """
        ids = [source_id(user_id, self.assistant_id, m) for m in history]
        horizon = max((i for i in ids if i is not None), default=0)
        if not horizon:
            return []
        rows = {r['id']: r for r in self.database_manager.get_messages_without_aggregate(user_id)
                if r['id'] <= horizon}
        live = [rows.pop(i) for i in ids if i in rows]
        return [*rows.values(), *live] if live else []

    async def prepare_context(self, user_id: str, context_manager,
                              current_message: str, before_message=None):
        """Wait only if the answer would otherwise lose a persisted prefix."""
        history = context_manager.get_conversation_history(user_id, before_message=before_message)

        def read_window():
            visible, summary = context_manager.context_window(user_id, current_message, history)
            if not visible:
                return visible, summary, []
            boundary = source_id(user_id, self.assistant_id, visible[0])
            if boundary is None:
                logger.warning('No durable visible boundary for %s; retaining bounded context', user_id)
                return visible, summary, []
            pending = self._pending_snapshot(user_id, history)
            cut = next((i for i, row in enumerate(pending) if row['id'] == boundary), 0)
            return visible, summary, pending[:cut]

        visible, summary, missing = read_window()
        if missing:
            async with self._lock(user_id):
                # The background writer may have finished while we waited.
                visible, summary, missing = read_window()
                if missing:
                    await self._create_level1_aggregate(
                        user_id, missing, self.database_manager.get_latest_l1_aggregate(user_id),
                    )
                    visible, summary = context_manager.context_window(user_id, current_message, history)
        return context_manager._format_messages_with_timestamps(visible), summary

    async def compress_context_background(self, user_id: str,
                                          last_context_messages: List[Dict]) -> None:
        """Compress one small complete prefix of the committed turn snapshot."""
        try:
            async with self._lock(user_id):
                messages = await self._find_messages_to_compress(user_id, last_context_messages)
                if messages:
                    await self._create_level1_aggregate(
                        user_id, messages, self.database_manager.get_latest_l1_aggregate(user_id),
                    )
            if self.memory_stores is not None:
                store = self.memory_stores.writer_for_user(user_id)
                if store is not None:
                    await store.update_from_compression(
                        user_id, self.database_manager, use_deepseek_flash=self.deepseek_l1,
                    )
        except Exception:
            logger.exception('Background compression failed for %s', user_id)

    async def _find_messages_to_compress(self, user_id: str,
                                         last_context_messages: List[Dict]) -> List[Dict]:
        window_settings = self._window()
        CONTEXT_MAX_CHARS = window_settings.max_chars
        CONTEXT_MAX_PAIRS = window_settings.max_pairs
        CONTEXT_MIN_PAIRS = window_settings.min_pairs

        if not last_context_messages or source_id(user_id, self.assistant_id, last_context_messages[-1]) is None:
            return []
        pending = self._pending_snapshot(user_id, last_context_messages)
        starts = [i for i, row in enumerate(pending) if row['role'] == 'user']
        if len(starts) <= CONTEXT_MIN_PAIRS:
            return []
        # Allow up to 10% for the next input. With only two eligible rows
        # reserve a third as much so a short batch can grow while it fits.
        limit = starts[-CONTEXT_MIN_PAIRS]
        batch = min(6, limit)
        reserve = (CONTEXT_MAX_CHARS // 10) * batch // 6
        # The next question occupies one RAM slot, even if it is very short.
        window = filter_history_by_limits(
            pending[-(2 * CONTEXT_MAX_PAIRS - 1):], available_chars=CONTEXT_MAX_CHARS - reserve,
            min_pairs=CONTEXT_MIN_PAIRS, max_pairs=CONTEXT_MAX_PAIRS, max_chars=CONTEXT_MAX_CHARS,
        )
        overflow = len(pending) - len(window)
        if not overflow:
            return []
        cut = next(i for i in starts if i >= min(limit, max(overflow, batch)))
        return pending[:cut]

    async def _create_level1_aggregate(self, user_id: str,
                                       messages_to_compress: List[Dict],
                                       existing_aggregate: Optional[Dict]) -> Optional[int]:
        """Create or extend an L1 summary."""
        try:
            extend = bool(existing_aggregate and existing_aggregate['messages_count']
                          + len(messages_to_compress) <= self.L1_MESSAGES_THRESHOLD)
            existing_messages = []
            if extend:
                existing_messages = self.database_manager.get_messages_by_aggregate_id(
                    existing_aggregate['id']
                )
                if len(existing_messages) != existing_aggregate['messages_count']:
                    logger.warning('Incomplete L1 originals for %s; retaining previous summary', user_id)
                    return None

            all_messages = existing_messages + messages_to_compress
            # Bound attachment previews.
            processed_messages = [
                self._truncate_message_files(msg) for msg in all_messages
            ]

            # Format all original messages, including any previous segment.
            messages_text = self._format_messages_for_compression(processed_messages)

            # Build the variable part of the prompt.
            user_prompt = LEVEL1_COMPRESS_USER_PROMPT.format(
                new_messages=messages_text
            )

            request = dict(
                prompt=user_prompt,
                system_prompt=LEVEL1_COMPRESS_SYSTEM_PROMPT,
                purpose="context_compression_l1",
                user_id=user_id,
            )
            if self.deepseek_l1:
                result = await self.gateway.complete(ModelCall(
                    **request, model_class=WRITER, max_tokens=6096,
                ))
                response = result.content
            else:
                response = (await self.gateway.complete(ModelCall(
                    **request, model_class=L1_LEGACY, max_tokens=2000, temperature=0.3,
                ))).content

            compressed_content = response.strip()
            if not compressed_content:
                # A failed model call returns an empty text: keep the summary and
                # leave the messages unmarked so a later turn compresses them.
                logger.warning(f"Empty summary for {user_id}, keeping the previous L1 summary")
                return None

            aggregate_id = self.database_manager.save_l1_batch(
                user_id, compressed_content, messages_to_compress,
                existing_aggregate, extend,
                update_memory=self.memory_stores is not None
                and self.memory_stores.writer_for_user(user_id) is not None,
                previous_originals=existing_messages,
            )
            if not aggregate_id:
                logger.warning('L1 batch not committed for %s; sources remain retryable', user_id)

            return aggregate_id

        except Exception:
            logger.exception("Could not save an L1 summary")
            return None

    def _truncate_message_files(self, message: Dict) -> Dict:
        """Redact inline image bytes and shorten file bodies in the L1 prompt."""
        def truncate_file(match):
            filename, body = match.groups()
            preview = self._sanitize_file_content_for_history(body.strip())
            return f"[FILE CONTENT {filename}]\n{preview}\n[END FILE {filename}]"

        content = PERSISTED_FILE_BLOCK.sub(truncate_file, message.get('content', ''))
        content, count = redact_embedded_image_data(content)
        if count:
            content = embedded_image_notice(count) + content
        return {**message, "content": content}

    def _sanitize_file_content_for_history(self, file_content: str) -> str:
        """Redact and bound one persisted file body before history replay."""
        file_content, embedded_image_count = redact_embedded_image_data(file_content)
        if embedded_image_count:
            file_content = embedded_image_notice(embedded_image_count) + file_content

        if len(file_content) <= self.FILE_TRUNCATE_CHARS * 2:
            return file_content

        return (
            file_content[:self.FILE_TRUNCATE_CHARS]
            + "\n...[content truncated]...\n"
            + file_content[-self.FILE_TRUNCATE_CHARS:]
        )

    def _format_messages_for_compression(self, messages: List[Dict]) -> str:
        """Format the input for the summary prompt."""
        lines = []
        for msg in messages:
            role = "User" if msg['role'] == 'user' else "Assistant"
            if msg.get("memory_context_only"):
                role = "Context only (unattributed)"
            timestamp = msg.get('timestamp', '')
            content = msg.get('content', '')

            try:
                dt = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
                date_str = dt.strftime('%d.%m.%Y %H:%M')
            except (ValueError, AttributeError):
                date_str = timestamp

            lines.append(f"[{date_str}] {role}: {content}")

        return "\n\n".join(lines)
