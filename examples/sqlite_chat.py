"""Offline demo of the write and read paths. Single process, one assistant, test data only.

The log, the batch queue and the profiles share one SQLite database (a file or ":memory:").
"""

import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from kinmem import ContextCompressor, ModelReply, QueryMemoryStores, SQLiteProfileStore
from quickstart import create_profile


class ChatLog:
    assistant_id = "demo"

    def __init__(self, database=":memory:"):
        self.db = sqlite3.connect(database)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, uid, timestamp, role, content,
                                                memory_context_only DEFAULT 0, reply_to, aggregate_id);
            CREATE TABLE IF NOT EXISTS summaries(id INTEGER PRIMARY KEY, uid, content, messages_count);
            CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, uid, token UNIQUE, sources,
                                               failures DEFAULT 0, retry_after DEFAULT 0);
        """)
        # Profiles join the queue's transactions on this connection.
        self.profiles = SQLiteProfileStore(self.db, self.assistant_id)

    def rows(self, sql, *args):
        return [dict(row) for row in self.db.execute(sql, args)]

    def append(self, uid, timestamp, role, content):
        with self.db:
            row_id = self.db.execute(
                "INSERT INTO messages(uid,timestamp,role,content) VALUES (?,?,?,?)",
                (uid, timestamp, role, content),
            ).lastrowid
        return {"id": row_id, "timestamp": timestamp, "role": role, "content": content,
                "_memory_source": {"user_id": uid, "assistant_id": self.assistant_id,
                                   "id": row_id, "sha256": hashlib.sha256(content.encode()).hexdigest()}}

    def search(self, uid, literal):
        """One possible host search. Here the caller supplies an exact substring."""
        return self.rows("SELECT id,timestamp,role,content,memory_context_only FROM messages WHERE uid=? "
                         "AND instr(content,?)>0 ORDER BY id DESC LIMIT 20", uid, literal)

    def get_messages_without_aggregate(self, user_id):
        return self.rows("SELECT * FROM messages WHERE uid=? AND aggregate_id IS NULL ORDER BY id", user_id)

    def get_latest_l1_aggregate(self, user_id):
        return next(iter(self.rows("SELECT * FROM summaries WHERE uid=? ORDER BY id DESC LIMIT 1", user_id)), None)

    def get_messages_by_aggregate_id(self, aggregate_id):
        # Aggregate IDs are globally unique in this database.
        return self.rows("SELECT * FROM messages WHERE aggregate_id=? ORDER BY id", aggregate_id)

    def save_l1_batch(self, user_id, content, new_messages, latest, extend, *, update_memory, previous_originals):
        with self.db:
            count = len(new_messages) + len(previous_originals)
            if extend:
                key = latest["id"]
                self.db.execute("UPDATE summaries SET content=?,messages_count=? WHERE id=? AND uid=?",
                                (content, count, key, user_id))
            else:
                key = self.db.execute("INSERT INTO summaries(uid,content,messages_count) VALUES (?,?,?)",
                                      (user_id, content, count)).lastrowid
            for row in new_messages:
                changed = self.db.execute("UPDATE messages SET aggregate_id=? WHERE uid=? "
                                          "AND id=? AND aggregate_id IS NULL", (key, user_id, row["id"]))
                if changed.rowcount != 1:
                    raise RuntimeError("Stale batch")
            if update_memory:
                # Message IDs only: the batch reads its rows from the log when processed.
                sources = json.dumps({"new": [row["id"] for row in new_messages],
                                      "previous": [row["id"] for row in previous_originals]})
                self.db.execute("INSERT INTO batches(uid,token,sources) VALUES (?,?,?)",
                                (user_id, uuid4().hex, sources))
            return key

    def batch_rows(self, batch):
        ids = json.loads(batch["sources"])
        sequence = ids["previous"] + ids["new"]
        found = {}
        for start in range(0, len(sequence), 500):   # stay below SQLite's variable limit
            chunk = sequence[start:start + 500]
            found.update((row["id"], row) for row in self.rows(
                f"SELECT id,timestamp,role,content,memory_context_only,reply_to FROM messages "
                f"WHERE uid=? AND id IN ({','.join('?' * len(chunk))})", batch["uid"], *chunk))
        return {key: [found.get(message_id) for message_id in group] for key, group in ids.items()}

    def next_query_memory_batch(self, user_id):
        rows = self.rows("SELECT *,retry_after<=strftime('%s','now')+0 AS ready FROM batches "
                         "WHERE uid=? ORDER BY id LIMIT 1", user_id)
        if rows and rows[0]["ready"]:
            return rows[0], self.batch_rows(rows[0])

    def defer_query_memory_batch(self, user_id, token, *, count_failure=True):
        with self.db:
            self.db.execute("UPDATE batches SET retry_after=strftime('%s','now')+300, "
                            "failures=failures+? WHERE uid=? AND token=?", (count_failure, user_id, token))

    def finish_query_memory_batch(self, user_id, batch, rows, publish):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            head = self.rows("SELECT * FROM batches WHERE uid=? ORDER BY id LIMIT 1", user_id)
            if not head or head[0]["token"] != batch["token"] or self.batch_rows(head[0]) != rows:
                return False
            publish()   # writes the profile in this transaction
            self.db.execute("DELETE FROM batches WHERE id=?", (batch["id"],))
        return True


class FixtureGateway:
    """Script model decisions for this one conversation. The library still validates them."""

    async def complete(self, call):
        if call.purpose == "context_compression_l1":
            return ModelReply("[2026-04-02] Mel will stage a play on June 2.")
        data = json.loads(call.prompt)
        if call.purpose == "memory_profile_update":
            source = data["new_messages"][2]
            return ModelReply(json.dumps({"edits": [{
                "action": "add_record", "subject": "Mel", "field": "Opening night",
                "text": "The play opens on June 2.", "sources": [source["id"]],
            }]}))
        if call.purpose == "memory_query_select":
            keys = [row["id"] for row in data["memory_store"]["records"]
                    if row["id"] not in data["memory_store"]["fixed_core_ids"]]
            return ModelReply(json.dumps({"record_ids": keys, "histories": []}))
        if call.purpose == "memory_raw_compact":
            key = data["conversation_history"][0]["id"]
            return ModelReply(f"Mel's play opens on June 2 ({key}).")
        raise ValueError(call.purpose)


async def main():
    with TemporaryDirectory() as folder:
        database = Path(folder) / "chat.sqlite3"
        log, gateway = ChatLog(database), FixtureGateway()
        uid = "u1"
        first = log.append(uid, "2026-04-01", "user", "I'm Mel.")
        create_profile(log.profiles, uid, first)
        stores = QueryMemoryStores(gateway, log.profiles)
        compressor = ContextCompressor(log, gateway, log.assistant_id, memory_stores=stores)
        history = [first]
        for n in range(1, 21):
            day = f"2026-04-{n:02}"
            if n == 2:
                history.append(log.append(uid, day, "user", "My play opens on June 2."))
            elif n > 2:
                history.append(log.append(uid, day, "user", f"Rehearsal {n} finished."))
            history.append(log.append(uid, day, "assistant", "Thanks for the update!"))
        # Process one eligible prefix. In a chat service schedule this after every completed turn.
        await compressor.compress_context_background(uid, history)
        print("Summary:", log.get_latest_l1_aggregate(uid)["content"])
        assert len(log.profiles.load_profile(uid)[0]["records"]) == 2
        assert log.next_query_memory_batch(uid) is None
        log.append("u2", "2026-04-21", "user", "My play opens tomorrow.")
        hits = log.search(uid, "play")
        assert len(hits) == 1
        assert hits[0]["id"] == history[2]["id"]
        combined = await stores.for_user(uid).synthesize("When is opening night?", uid, raw_fragments=hits)
        assert f"(db:{history[2]['id']})" in combined.context and "tomorrow" not in combined.context
        log.db.close()
        # Reopen the database and withhold the search hits. Only the saved card can supply the date.
        log = ChatLog(database)
        reopened = QueryMemoryStores(FixtureGateway(), log.profiles)
        result = await reopened.for_user(uid).synthesize("When is opening night?", uid)
        print(result.context)
        assert "June 2" in result.context and "tomorrow" not in result.context
        assert any(span["kind"] == "curated" and span["source_ids"] == [history[2]["id"]]
                   and "June 2" in result.context[span["start"]:span["end"]] for span in result.provenance)
        log.db.close()


if __name__ == "__main__":
    asyncio.run(main())
