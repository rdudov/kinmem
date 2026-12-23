"""The benchmark's host for kinmem.

Kinmem leaves storage and model routing to its host (`kinmem.contracts`). This module is
that host for a replay, built on the library's own reference parts:

* `ChatLog`: kinmem's reference `SQLiteConversationLog` (messages, L1 summaries, the batch
  queue, search, keyword index) in one SQLite database per system and run, on the replay
  clock, with the profiles (`kinmem.SQLiteProfileStore`) on the same connection, so a
  profile write and its queue acknowledgment commit together;
* `Conversation`: the live history the `plain_search` baseline picks its phrases from;
* `Gateway`: `kinmem.ModelGateway` over the harness client, one role per model class.

What is measured for `ours` (window, five summaries, search phrases, ranking and excerpts,
the memory block, the raw fallback) is `kinmem.ContextAssembler`, not code of this harness.
The published run (`results/en-2026-12-22`) used the companion application as host;
METHOD.md lists the differences.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from kinmem import (READER, SERVICE, STRONG, WRITER, ModelCall, ModelReply, SQLiteConversationLog,
                    SQLiteProfileStore, WindowSettings)
from kinmem._sqlite import transaction
from kinmem.search import history_search_terms, rank_hits

from bench import clock
from bench.llm import LLMClient, LLMError

log = logging.getLogger("bench.host")

USER_ID = "bench_user"
ASSISTANT_ID = "bench"
#: A deferred batch is retried after this many seconds of conversation time (bench.clock).
RETRY_SECONDS = 300


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

#: Model class -> harness role, and the role used when a config does not define it.
ROLES = {SERVICE: ("cheap", "cheap"), WRITER: ("writer", "cheap"), READER: ("raw_compact", "cheap"),
         STRONG: ("compaction", "answer")}
#: The host default when kinmem leaves temperature unset (the measured host used the same).
DEFAULT_TEMPERATURE = 0.7


class Gateway:
    """kinmem.ModelGateway over the harness client. A failed or expired call is an empty reply."""

    def __init__(self, client: LLMClient):
        self.client = client
        self.roles = {cls: role if role in client.backends else fallback for cls, (role, fallback) in ROLES.items()}

    async def complete(self, call: ModelCall) -> ModelReply:
        messages = ([{"role": "system", "content": call.system_prompt}] if call.system_prompt else []) + [
            {"role": "user", "content": call.prompt}]
        temperature = DEFAULT_TEMPERATURE if call.temperature is None else call.temperature
        request = self.client.complete(self.roles[call.model_class], messages, max_tokens=call.max_tokens,
                                       temperature=temperature, json_schema=call.json_schema, purpose=call.purpose)
        try:
            reply = await (asyncio.wait_for(request, call.timeout) if call.timeout else request)
        except (LLMError, asyncio.TimeoutError) as exc:
            log.warning("model call failed (%s): %r", call.purpose, exc)
            return ModelReply("")
        return ModelReply(reply.text or "", reply.call_id)


# ---------------------------------------------------------------------------
# The chat log (kinmem.SearchableLog)
# ---------------------------------------------------------------------------

class ChatLog(SQLiteConversationLog):
    """kinmem's reference log and profiles of one replay in one SQLite file, on the replay clock."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        super().__init__(sqlite3.connect(str(self.path)), ASSISTANT_ID, retry_seconds=RETRY_SECONDS,
                         clock=lambda: clock.now().timestamp())
        self.profiles = SQLiteProfileStore(self.db, ASSISTANT_ID)

    def rows(self, sql: str, *args) -> list[dict]:
        return self._rows(sql, *args)

    @classmethod
    def schema_mismatch(cls, path: str | Path) -> str | None:
        """None if the database at `path` has every table and column this log writes, else what differs.

        Opened read-only, so a check changes nothing.
        """
        def columns(db):
            tables = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {t: [c[1] for c in db.execute(f"PRAGMA table_info({t})")] for t in tables}

        expected = columns(cls(":memory:").db)
        found = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
        try:
            actual = columns(found)
        finally:
            found.close()
        differ = [f"{t}{'' if t in actual else ' (missing)'}" for t, cols in expected.items() if actual.get(t) != cols]
        return f"tables differ from the current log: {', '.join(differ)}" if differ else None

    def add(self, role: str, content: str, ts: datetime) -> dict:
        """Store one replayed message; its history entry is bound to the row."""
        return self.append(USER_ID, role, content, timestamp=ts.isoformat())

    def remove(self, row_id: int) -> None:
        """Delete a probe question's row; the next message reuses its id, as if it was never stored."""
        with transaction(self.db):
            self.db.execute("DELETE FROM kinmem_messages WHERE id=?", (row_id,))

    def head(self, user_id: str = USER_ID) -> dict | None:
        return self._head(user_id)

    def release_deferred(self) -> int:
        """Make deferred batches due now: a checkpoint drains the queue at a fixed replay time."""
        with transaction(self.db):
            return self.db.execute("UPDATE kinmem_batches SET retry_at=0 WHERE user_id=? AND retry_at>0",
                                   (USER_ID,)).rowcount

    def queued(self) -> list[dict]:
        return self.rows("SELECT id, token, failures, retry_at FROM kinmem_batches WHERE user_id=? ORDER BY id",
                         USER_ID)

    def search(self, terms: list[str], *, both_roles: bool, limit: int | None,
               visible_rows=frozenset()) -> list[dict]:
        """kinmem's literal search in a baseline's mode (`plain_search`: user turns only, at most `limit`)."""
        terms = history_search_terms(terms)
        if not terms:
            return []
        return rank_hits(self.search_messages(USER_ID, terms), terms, both_roles=both_roles, limit=limit,
                         exclude_ids={row_id for row_id, _role, _content in visible_rows})

    # -- snapshots -------------------------------------------------------------

    def snapshot(self, dest: Path) -> None:
        out = sqlite3.connect(str(dest))
        try:
            self.db.backup(out)
        finally:
            out.close()

    def restore(self, src: Path) -> None:
        source = sqlite3.connect(str(src))
        try:
            source.backup(self.db)
        finally:
            source.close()


# ---------------------------------------------------------------------------
# The live conversation
# ---------------------------------------------------------------------------

class Conversation:
    """The last `2 * max_pairs` messages as they arrive, each bound to its row in the log."""

    def __init__(self, log: ChatLog, window: WindowSettings | None = None):
        self.log = log
        self.window = window or WindowSettings()
        self.history: list[dict] = []

    def add(self, entry: dict) -> dict:
        self.history = [*self.history, entry][-2 * self.window.max_pairs:]
        return entry

    def reload(self) -> None:
        """Rebuild the window from the log after a restore, as an uninterrupted replay would hold it."""
        rows = self.log.rows("SELECT id, role, content, timestamp FROM kinmem_messages WHERE user_id=? "
                             "ORDER BY id DESC LIMIT ?", USER_ID, 2 * self.window.max_pairs)
        self.history = []
        for row in reversed(rows):
            self.add({**row, "_memory_source": {
                "user_id": USER_ID, "assistant_id": ASSISTANT_ID, "id": row["id"],
                "sha256": hashlib.sha256(row["content"].encode()).hexdigest()}})

    def get_conversation_history(self, user_id=USER_ID) -> list[dict]:
        return list(self.history)


def visible_rows(recent: list[dict]) -> set[tuple[int, str, str]]:
    """(row id, role, content) of the messages the answer window shows whole."""
    return {(m["_memory_source"]["id"], m["role"], m["content"]) for m in recent if m.get("_memory_source")}
