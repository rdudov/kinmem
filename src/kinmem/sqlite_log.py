"""Reference conversation log on the standard library's sqlite3: messages, L1 summaries, the batch queue.

For an application without a message store of its own. One that already keeps its chat
history implements `kinmem.SearchableLog` on its own tables instead and never copies the
history here. Pass the same connection to `SQLiteProfileStore`, so a profile write and the
acknowledgment of its batch commit together.

Schema (created if missing):

    kinmem_messages(id, assistant_id, user_id, timestamp, role, content, memory_context_only,
                    reply_to, aggregate_id, keywords)
    kinmem_summaries(id, assistant_id, user_id, content, messages_count)
    kinmem_batches(id, assistant_id, user_id, token, sources, failures, retry_at)
    kinmem_write_pauses(assistant_id, user_id, state)

Search reads the user's messages and compares casefolded text in Python, as the measured
benchmark host did: exact for every script, no SQLite extension, linear in the user's
history. A large log is better served by the host's own index behind `search_messages`.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Optional
from uuid import uuid4

from ._sqlite import transaction
from .contracts import QueueState, RecoveryPause
from .text import FILE_START

SCHEMA = """
CREATE TABLE IF NOT EXISTS kinmem_messages(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    memory_context_only INTEGER NOT NULL DEFAULT 0,
    reply_to INTEGER,
    aggregate_id INTEGER,
    keywords TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS kinmem_messages_user ON kinmem_messages(assistant_id, user_id, aggregate_id);
CREATE INDEX IF NOT EXISTS kinmem_messages_order ON kinmem_messages(assistant_id, user_id, id);
CREATE TABLE IF NOT EXISTS kinmem_summaries(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    messages_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS kinmem_batches(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    sources TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS kinmem_batches_fifo ON kinmem_batches(assistant_id, user_id, id);
CREATE TABLE IF NOT EXISTS kinmem_write_pauses(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY(assistant_id, user_id)
);
"""

MESSAGE_COLUMNS = "id, timestamp, role, content, memory_context_only, reply_to"


class SQLiteConversationLog:
    """`kinmem.SearchableLog` for one assistant in a host-owned sqlite3 connection.

    Every write is atomic in every accepted connection mode: its own transaction, committed or
    rolled back as a whole (a failed COMMIT included), or a savepoint inside the transaction the
    caller holds, which then commits with the caller's. `finish_query_memory_batch` runs the
    profile write inside it.
    A deferred batch becomes ready `retry_seconds` after `clock()` (seconds since the epoch).
    """

    def __init__(self, connection: sqlite3.Connection, assistant_id: str, *, retry_seconds: float = 300,
                 clock: Callable[[], float] = time.time) -> None:
        if getattr(connection, "autocommit", None) is False:
            # Each write commits on its own; a connection that always holds a transaction cannot.
            raise ValueError("Use the default transaction control or autocommit=True")
        self.db = connection
        self.assistant_id = str(assistant_id)
        self.retry_seconds = retry_seconds
        self.clock = clock
        with transaction(self.db):
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    self.db.execute(statement)

    def _rows(self, sql: str, *args) -> list[dict]:
        cursor = self.db.execute(sql, args)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor]

    def _key(self, user_id) -> tuple[str, str]:
        return self.assistant_id, str(user_id)

    def append(self, user_id: str, role: str, content: str, *, timestamp: Optional[str] = None,
               memory_context_only: bool = False, reply_to: Optional[int] = None) -> dict:
        """Store one committed message and return its history entry, bound to the row by `_memory_source`."""
        timestamp = timestamp or datetime.now(timezone.utc).isoformat()
        with transaction(self.db):
            row_id = self.db.execute(
                "INSERT INTO kinmem_messages(assistant_id, user_id, timestamp, role, content, memory_context_only, "
                "reply_to) VALUES (?,?,?,?,?,?,?)",
                (*self._key(user_id), timestamp, role, content, int(memory_context_only), reply_to)).lastrowid
        return {"id": row_id, "timestamp": timestamp, "role": role, "content": content,
                "_memory_source": {"user_id": str(user_id), "assistant_id": self.assistant_id, "id": row_id,
                                   "sha256": hashlib.sha256(content.encode()).hexdigest()}}

    # -- L1 summaries (kinmem.ConversationLog) -------------------------------------------------

    def get_messages_without_aggregate(self, user_id):
        return self._rows(f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
                          "AND aggregate_id IS NULL ORDER BY id", *self._key(user_id))

    def get_messages_by_ids(self, user_id, ids):
        ids = list(ids)
        return [row for chunk in (ids[n:n + 500] for n in range(0, len(ids), 500)) for row in self._rows(
            f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
            f"AND id IN ({','.join('?' * len(chunk))})", *self._key(user_id), *chunk)]

    def get_latest_l1_aggregate(self, user_id):
        return next(iter(self.get_l1_aggregates(user_id, 1)), None)

    def get_l1_aggregates(self, user_id, limit):
        return self._rows("SELECT id, content, messages_count FROM kinmem_summaries WHERE assistant_id=? "
                          "AND user_id=? ORDER BY id DESC LIMIT ?", *self._key(user_id), limit)

    def get_messages_by_aggregate_id(self, aggregate_id):
        # Summary IDs are unique in the database, so the summary names its user.
        return self._rows(f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND aggregate_id=? "
                          "ORDER BY id", self.assistant_id, aggregate_id)

    def save_l1_batch(self, user_id, content, new_messages, latest, extend, *, update_memory, previous_originals):
        key = self._key(user_id)
        with transaction(self.db):
            count = len(new_messages) + len(previous_originals)
            if extend:
                summary_id = latest["id"]
                self.db.execute("UPDATE kinmem_summaries SET content=?, messages_count=? "
                                "WHERE id=? AND assistant_id=? AND user_id=?", (content, count, summary_id, *key))
            else:
                summary_id = self.db.execute(
                    "INSERT INTO kinmem_summaries(assistant_id, user_id, content, messages_count) VALUES (?,?,?,?)",
                    (*key, content, count)).lastrowid
            for row in new_messages:
                changed = self.db.execute("UPDATE kinmem_messages SET aggregate_id=? WHERE assistant_id=? "
                                          "AND user_id=? AND id=? AND aggregate_id IS NULL", (summary_id, *key, row["id"]))
                if changed.rowcount != 1:
                    raise RuntimeError("stale L1 batch")   # rolls back the whole batch
            if update_memory:
                # Message IDs only: the batch reads its rows from the log when processed.
                sources = json.dumps({"new": [row["id"] for row in new_messages],
                                      "previous": [row["id"] for row in previous_originals]})
                self.db.execute("INSERT INTO kinmem_batches(assistant_id, user_id, token, sources) VALUES (?,?,?,?)",
                                (*key, uuid4().hex, sources))
            return summary_id

    # -- the batch queue (kinmem.BatchQueue) ---------------------------------------------------

    def _batch_rows(self, batch) -> dict:
        ids = json.loads(batch["sources"])
        sequence = ids["previous"] + ids["new"]
        found = {}
        for start in range(0, len(sequence), 500):   # below SQLite's variable limit
            chunk = sequence[start:start + 500]
            found.update((row["id"], row) for row in self._rows(
                f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
                f"AND id IN ({','.join('?' * len(chunk))})", self.assistant_id, batch["user_id"], *chunk))
        return {key: [found.get(message_id) for message_id in group] for key, group in ids.items()}

    def _head(self, user_id) -> Optional[dict]:
        return next(iter(self._rows("SELECT * FROM kinmem_batches WHERE assistant_id=? AND user_id=? "
                                    "ORDER BY id LIMIT 1", *self._key(user_id))), None)

    def next_query_memory_batch(self, user_id):
        with transaction(self.db):
            head = self._head(user_id)
            now = self.clock()
            if head is not None and head["retry_at"] <= now:
                pause = self._pause(user_id)
                if pause is None or pause.retry_at <= now:
                    return head, self._batch_rows(head)
        return None

    def defer_query_memory_batch(self, user_id, token, *, count_failure=True):
        with transaction(self.db):
            self.db.execute("UPDATE kinmem_batches SET retry_at=?, failures=failures+? "
                            "WHERE assistant_id=? AND user_id=? AND token=?",
                            (self.clock() + self.retry_seconds, int(count_failure), *self._key(user_id), token))

    def _pause(self, user_id) -> RecoveryPause | None:
        row = self.db.execute("SELECT state FROM kinmem_write_pauses WHERE assistant_id=? AND user_id=?",
                              self._key(user_id)).fetchone()
        return RecoveryPause(**json.loads(row[0])) if row else None

    def query_memory_queue(self, user_id) -> QueueState:
        with transaction(self.db):
            head = self._head(user_id)
            pending, = self.db.execute("SELECT COUNT(*) FROM kinmem_batches WHERE assistant_id=? AND user_id=?",
                                       self._key(user_id)).fetchone()
            return QueueState(pending, head["id"] if head else None, head["retry_at"] if head else None,
                              self._pause(user_id))

    def _matches_head(self, user_id, batch, rows) -> bool:
        head = self._head(user_id)
        return head == batch and self._batch_rows(head) == rows

    def _set_pause(self, user_id, pause) -> None:
        if pause is None:
            self.db.execute("DELETE FROM kinmem_write_pauses WHERE assistant_id=? AND user_id=?", self._key(user_id))
        else:
            self.db.execute("INSERT INTO kinmem_write_pauses(assistant_id,user_id,state) VALUES(?,?,?) "
                            "ON CONFLICT(assistant_id,user_id) DO UPDATE SET state=excluded.state",
                            (*self._key(user_id), json.dumps(asdict(pause))))

    def transition_query_memory_batch(self, user_id, queued, *, expected_pause, pause,
                                      count_failure=False, drop=False, check=None) -> bool:
        with transaction(self.db, "BEGIN IMMEDIATE"):
            if self._pause(user_id) != expected_pause:
                return False
            if queued is not None:
                batch, rows = queued
                if not self._matches_head(user_id, batch, rows):
                    return False
                if check is not None:
                    check()
                if drop:
                    self.db.execute("DELETE FROM kinmem_batches WHERE id=?", (batch["id"],))
                else:
                    retry_at = batch["retry_at"] if pause else self.clock() + self.retry_seconds
                    self.db.execute("UPDATE kinmem_batches SET retry_at=?, failures=failures+? WHERE id=?",
                                    (retry_at, int(count_failure), batch["id"]))
            self._set_pause(user_id, pause)
        return True

    def finish_query_memory_batch(self, user_id, batch, rows, publish):
        with transaction(self.db, "BEGIN IMMEDIATE"):
            if not self._matches_head(user_id, batch, rows):
                return False
            publish()   # writes the profile in this transaction
            self.db.execute("DELETE FROM kinmem_batches WHERE id=?", (batch["id"],))
            self._set_pause(user_id, None)
        return True

    # -- search and the reply context (kinmem.SearchableLog) -----------------------------------

    def search_messages(self, user_id, terms):
        if not terms:
            return []
        return [row for row in self._rows(
            f"SELECT {MESSAGE_COLUMNS}, keywords FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
            "AND instr(content, ?)=0", *self._key(user_id), FILE_START)
            if any(term in text for text in (row["content"].casefold(), row["keywords"].casefold())
                   for term in terms)]

    def get_recent_messages(self, user_id, limit):
        return self._rows(f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
                          "AND instr(content, ?)=0 ORDER BY timestamp DESC, id DESC LIMIT ?",
                          *self._key(user_id), FILE_START, limit)

    def get_messages_before(self, user_id, message_id, limit):
        return self._rows(f"SELECT {MESSAGE_COLUMNS} FROM kinmem_messages WHERE assistant_id=? AND user_id=? "
                          "AND id<? ORDER BY id DESC LIMIT ?", *self._key(user_id), message_id, limit)

    def save_message_keywords(self, user_id, message_id, keywords):
        with transaction(self.db):
            self.db.execute("UPDATE kinmem_messages SET keywords=? WHERE assistant_id=? AND user_id=? AND id=?",
                            (keywords, *self._key(user_id), message_id))
