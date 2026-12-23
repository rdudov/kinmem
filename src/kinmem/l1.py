"""L1 compression: old turns leave the recent window as dated summaries and queue a writer batch."""

import asyncio
import hashlib
import logging
from datetime import datetime
from weakref import WeakValueDictionary
from typing import Callable, Dict, List, Optional

from .compression_prompts import (
    LEVEL1_COMPRESS_SYSTEM_PROMPT,
    LEVEL1_COMPRESS_USER_PROMPT,
)
from .contracts import (WRITER, ContextSource, ConversationLog, EventSink, ModelCall, ModelGateway, WindowSettings,
                        no_events)
from .text import PERSISTED_FILE_BLOCK, embedded_image_notice, redact_embedded_image_data
from .window import filter_history_by_limits, source_id

logger = logging.getLogger(__name__)


def _answers_after_questions(rows: List[Dict]) -> List[Dict]:
    """`rows` in log order, each answer whose `reply_to` is an earlier listed question moved to that question's exchange."""
    questions = {row['id'] for row in rows if row['role'] == 'user'}
    answers: Dict[int, List[Dict]] = {}
    order = []
    for row in rows:
        question = row.get('reply_to')
        if row['role'] != 'user' and question in questions and question < row['id']:
            answers.setdefault(question, []).append(row)
        else:
            order.append(row)
    return [moved for row in order for moved in (row, *answers.get(row['id'], ()))]


class ContextCompressor:
    """Compress old messages and queue profile updates."""

    def __init__(self, database_manager: ConversationLog,
                 gateway: ModelGateway, assistant_id: str, *,
                 memory_stores=None, window: WindowSettings | Callable[[], WindowSettings] | None = None,
                 events: EventSink | None = None):
        self.database_manager = database_manager
        self.gateway = gateway
        self.assistant_id = assistant_id
        self.memory_stores = memory_stores
        self._events = events or no_events
        # Users whose initial load (kinmem.bootstrap) holds their lock: a reply never waits for it.
        self._bootstrapping: set[str] = set()
        # Passed texts that differ from their log rows, by user and row id, kept in this process
        # until the row can no longer enter an L1 request: the passed text is what is summarized.
        self._diverged: Dict[str, Dict[int, str]] = {}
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

    def _report(self, event: str, **fields) -> None:
        try:
            self._events("memory.l1", event, **fields)
        except Exception:
            logger.exception("Event handler failed")

    def _pending_snapshot(self, user_id: str, passed: List[Dict]) -> List[Dict]:
        """The unsummarized rows of the log, in conversation order, with the passed messages' own text.

        `passed` is what the host handed in: the turn, or more of the conversation. A passed
        message with a valid `_memory_source` stands for the unsummarized log row with that id,
        with its passed text; if the row holds a different text, `source_mismatch` is reported
        (id and both sha256) and the passed text is kept and summarized whenever that row is,
        also in a later call. Rows up to the
        newest such id are taken; without one (the turn is not in the log yet), every
        unsummarized row is. An answer may be stored after the next question:
        a log row answering an earlier question (`reply_to`) follows that question's exchange,
        and the passed rows keep their passed order, as one block where the first of them stands.
        """
        logged = _answers_after_questions(self.database_manager.get_messages_without_aggregate(user_id))
        rows = {r['id']: r for r in logged}
        diverged = self._diverged.get(user_id, {})
        bound = []
        for message in passed:
            message_id = source_id(user_id, self.assistant_id, message)
            if message_id is None:
                continue
            row = rows.get(message_id)
            stored = row is not None and hashlib.sha256(row['content'].encode()).hexdigest()
            if stored and stored != message['_memory_source']['sha256']:
                # The passed text is the source; the row with this id is marked as processed.
                logger.warning('Message %s differs from its log row; summarizing the passed text', message_id)
                self._report('source_mismatch', message_id=message_id,
                             passed_sha256=message['_memory_source']['sha256'], stored_sha256=stored)
                diverged = self._diverged.setdefault(user_id, diverged)
                diverged[message_id] = message['content']
            bound.append((message_id, message))
        logged = self._with_passed_texts(user_id, logged)
        if not bound:
            return logged
        horizon = max(message_id for message_id, _ in bound)
        ordered = [row for row in logged if row['id'] <= horizon]
        texts = {}
        for message_id, message in bound:
            texts.setdefault(message_id, message['content'])
        live = [{**rows[i], 'content': text} for i, text in texts.items() if i in rows]
        if not live:
            return []
        at = next(n for n, row in enumerate(ordered) if row['id'] in texts)
        rest = [row for row in ordered if row['id'] not in texts]
        return [*rest[:at], *live, *rest[at:]]

    def _with_passed_texts(self, user_id: str, rows: List[Dict]) -> List[Dict]:
        diverged = self._diverged.get(user_id, {})
        return [{**row, 'content': diverged[row['id']]} if row['id'] in diverged else row for row in rows]

    def _forget_passed_texts(self, user_id: str, summarized: List[Dict], extendable: bool) -> None:
        """Drop kept texts of rows that no later L1 request can contain."""
        diverged = self._diverged.get(user_id)
        if not diverged or not summarized:
            return
        keep = {row['id'] for row in summarized} if extendable else set()
        last = max(row['id'] for row in summarized)
        for message_id in [i for i in diverged if i <= last and i not in keep]:
            del diverged[message_id]
        if not diverged:
            del self._diverged[user_id]

    def _exchanges(self, rows: List[Dict]) -> int:
        return sum(row['role'] == 'user' for row in rows)

    async def prepare_context(self, user_id: str, context_manager: ContextSource,
                              current_message: str, before_message=None):
        """Wait only if the answer would otherwise lose a persisted prefix.

        Returns the host's own `context_window` result: visible messages and summary.
        """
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
        if missing and (user_id in self._bootstrapping or self._exchanges(missing) > self._window().max_pairs):
            # A backlog is summarized in the background (or by kinmem.bootstrap), never in one
            # call on the reply path. This reply goes without the gap.
            logger.warning('%d unsummarized messages before the window of %s; not waiting for them',
                           len(missing), user_id)
            self._report('backlog', pending=len(missing), compressing=0)
            return visible, summary
        if missing:
            async with self._lock(user_id):
                # The background writer may have finished while we waited.
                visible, summary, missing = read_window()
                if missing:
                    await self._create_level1_aggregate(
                        user_id, missing, self.database_manager.get_latest_l1_aggregate(user_id),
                    )
                    visible, summary = context_manager.context_window(user_id, current_message, history)
        return visible, summary

    async def compress_context_background(self, user_id: str, turn: List[Dict]) -> None:
        """Compress one small complete prefix of the unsummarized conversation after a turn.

        `turn` is the user's message and the reply, as the assistant saw them, each with its
        `_memory_source` once it is in the log. Older unsummarized turns are read from the log.
        """
        try:
            async with self._lock(user_id):
                messages = await self._find_messages_to_compress(user_id, turn)
                if messages:
                    await self._create_level1_aggregate(
                        user_id, messages, self.database_manager.get_latest_l1_aggregate(user_id),
                    )
            if self.memory_stores is not None:
                store = self.memory_stores.for_user(user_id)
                if store is not None:
                    await store.update_from_compression(user_id, self.database_manager)
        except Exception:
            logger.exception('Background compression failed for %s', user_id)

    async def _find_messages_to_compress(self, user_id: str, turn: List[Dict]) -> List[Dict]:
        if not turn:
            return []
        pending = self._pending_snapshot(user_id, turn)
        cut = self._prefix_cut(pending)
        if self._exchanges(pending[:cut]) > self._window().max_pairs:
            chunk = self.backlog_chunk(pending)
            logger.warning('%d unsummarized messages for %s; summarizing the oldest %d', cut, user_id, chunk)
            self._report('backlog', pending=cut, compressing=chunk)
            cut = chunk
        return pending[:cut]

    def backlog_chunk(self, pending: List[Dict]) -> int:
        """How many of the oldest `pending` rows compression after each turn would have summarized first."""
        ends = [i for i, row in enumerate(pending) if row['role'] == 'user'][1:] + [len(pending)]
        return next((cut for end in ends if (cut := self._prefix_cut(pending[:end]))), 0)

    def _prefix_cut(self, pending: List[Dict]) -> int:
        """Length of the oldest whole exchanges of `pending` that no longer fit the window, or 0."""
        window_settings = self._window()
        CONTEXT_MAX_CHARS = window_settings.max_chars
        CONTEXT_MAX_PAIRS = window_settings.max_pairs
        CONTEXT_MIN_PAIRS = window_settings.min_pairs

        starts = [i for i, row in enumerate(pending) if row['role'] == 'user']
        if len(starts) <= CONTEXT_MIN_PAIRS:
            return 0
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
            return 0
        return next(i for i in starts if i >= min(limit, max(overflow, batch)))

    async def _create_level1_aggregate(self, user_id: str,
                                       messages_to_compress: List[Dict],
                                       existing_aggregate: Optional[Dict]) -> Optional[int]:
        """Create or extend an L1 summary."""
        try:
            extend = bool(existing_aggregate and existing_aggregate['messages_count']
                          + len(messages_to_compress) <= self.L1_MESSAGES_THRESHOLD)
            existing_messages = []
            if extend:
                existing_messages = self._with_passed_texts(user_id, self.database_manager.get_messages_by_aggregate_id(
                    existing_aggregate['id']
                ))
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

            # The budget includes the writer's reasoning as well as the summary.
            response = (await self.gateway.complete(ModelCall(
                prompt=user_prompt,
                system_prompt=LEVEL1_COMPRESS_SYSTEM_PROMPT,
                purpose="context_compression_l1",
                user_id=user_id,
                model_class=WRITER,
                max_tokens=6096,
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
                and self.memory_stores.for_user(user_id) is not None,
                previous_originals=existing_messages,
            )
            if not aggregate_id:
                logger.warning('L1 batch not committed for %s; sources remain retryable', user_id)
            else:
                self._forget_passed_texts(user_id, all_messages, len(all_messages) < self.L1_MESSAGES_THRESHOLD)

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
