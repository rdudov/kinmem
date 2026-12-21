"""Offline demo of the write and read paths. Single process, one assistant, test data only."""

import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from kinmem import ContextCompressor, ModelReply, QueryMemoryStores
from quickstart import create_profile


class ChatLog:
    assistant_id = "demo"

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE messages(id INTEGER PRIMARY KEY, uid, timestamp, role, content,
                                  memory_context_only DEFAULT 0, reply_to, aggregate_id);
            CREATE TABLE summaries(id INTEGER PRIMARY KEY, uid, content, messages_count);
            CREATE TABLE batches(id INTEGER PRIMARY KEY, uid, token UNIQUE, payload,
                                 failures DEFAULT 0, retry_after DEFAULT 0);
        """)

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
                payload = json.dumps({"new": new_messages, "previous": previous_originals})
                self.db.execute("INSERT INTO batches(uid,token,payload) VALUES (?,?,?)",
                                (user_id, uuid4().hex, payload))
            return key

    def next_query_memory_batch(self, user_id, *, published_token=None):
        rows = self.rows("SELECT *,retry_after<=strftime('%s','now')+0 AS ready FROM batches "
                         "WHERE uid=? ORDER BY id LIMIT 1", user_id)
        if rows and (rows[0]["ready"] or rows[0]["token"] == published_token):
            return rows[0], json.loads(rows[0]["payload"])

    def defer_query_memory_batch(self, user_id, token, *, count_failure=True):
        with self.db:
            self.db.execute("UPDATE batches SET retry_after=strftime('%s','now')+300, "
                            "failures=failures+? WHERE uid=? AND token=?", (count_failure, user_id, token))

    def finish_query_memory_batch(self, user_id, batch, rows, publish, *, published_token=None):
        with self.db:
            deleted = self.db.execute("DELETE FROM batches WHERE uid=? AND token=? AND id="
                                      "(SELECT min(id) FROM batches WHERE uid=?)",
                                      (user_id, batch["token"], user_id))
            if deleted.rowcount != 1:
                raise RuntimeError("Stale queue head")
            # A crash after file replacement can leave the queue head in SQLite.
            # The library checks the profile's batch token before publishing again.
            publish()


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
    log, gateway = ChatLog(), FixtureGateway()
    with TemporaryDirectory() as folder:
        uid = "u1"
        path = Path(folder) / "private" / "profile.json"
        first = log.append(uid, "2026-04-01", "user", "I'm Mel.")
        create_profile(path, first)
        stores = QueryMemoryStores(gateway, user_store_paths={uid: str(path)})
        compressor = ContextCompressor(log, gateway, log.assistant_id, deepseek_l1=True, memory_stores=stores)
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
        assert len(json.loads(path.read_text())["records"]) == 2
        assert log.next_query_memory_batch(uid) is None
        log.append("u2", "2026-04-21", "user", "My play opens tomorrow.")
        hits = log.search(uid, "play")
        assert len(hits) == 1
        assert hits[0]["id"] == history[2]["id"]
        combined = await stores.for_user(uid).synthesize("When is opening night?", uid, raw_fragments=hits)
        assert f"(db:{history[2]['id']})" in combined.context and "tomorrow" not in combined.context
        # Reopen the profile and withhold the search hits. Only the saved card can supply the date.
        reopened = QueryMemoryStores(FixtureGateway(), user_store_paths={uid: str(path)})
        result = await reopened.for_user(uid).synthesize("When is opening night?", uid)
        print(result.context)
        assert "June 2" in result.context and "tomorrow" not in result.context
        assert any(span["kind"] == "curated" and span["source_ids"] == [history[2]["id"]]
                   and "June 2" in result.context[span["start"]:span["end"]] for span in result.provenance)
    log.db.close()


if __name__ == "__main__":
    asyncio.run(main())
