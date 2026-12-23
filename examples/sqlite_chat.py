"""Offline demo of the write path and the reply context. Single process, one assistant, test data only.

The log (Kinmem's reference `SQLiteConversationLog`), the batch queue and the profiles share
one SQLite database. An application with its own message table implements
`kinmem.SearchableLog` on it instead of copying its history here.
"""

import asyncio
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from kinmem import (ContextAssembler, ContextCompressor, ModelReply, QueryMemoryStores, SQLiteConversationLog,
                    SQLiteProfileStore)
from quickstart import create_profile

ASSISTANT = "demo"


class FixtureGateway:
    """Script model decisions for this one conversation. The library still validates them."""

    async def complete(self, call):
        if call.purpose == "context_compression_l1":
            return ModelReply(content="[2026-04-02] Mel will stage a play on June 2.")
        if call.purpose == "search_keywords":
            return ModelReply(content=json.dumps(obj={"main_topic": "opening night", "keywords": ["play", "opens"],
                                                      "keywords_alt": []}))
        data = json.loads(s=call.prompt)
        if call.purpose == "memory_profile_update":
            source = data["new_messages"][2]
            return ModelReply(content=json.dumps(obj={"edits": [{
                "action": "add_record", "subject": "Mel", "field": "Opening night",
                "text": "The play opens on June 2.", "sources": [source["id"]],
            }]}))
        if call.purpose == "memory_query_select":
            keys = [row["id"] for row in data["memory_store"]["records"]
                    if row["id"] not in data["memory_store"]["fixed_core_ids"]]
            return ModelReply(content=json.dumps(obj={"record_ids": keys, "histories": []}))
        if call.purpose == "memory_raw_compact":
            best = next(row for row in data["conversation_history"] if row.get("match_rank") == 1)
            return ModelReply(content=f"Mel's play opens on June 2 ({best['id']}).")
        raise ValueError(call.purpose)


def open_memory(database, gateway):
    db = sqlite3.connect(database=database)
    log = SQLiteConversationLog(connection=db, assistant_id=ASSISTANT)
    # The same connection, so profile writes join the queue's transactions.
    profiles = SQLiteProfileStore(connection=db, assistant_id=ASSISTANT)
    stores = QueryMemoryStores(gateway=gateway, store=profiles)
    compressor = ContextCompressor(database_manager=log, gateway=gateway, assistant_id=ASSISTANT,
                                   memory_stores=stores)
    return db, log, profiles, stores, compressor, ContextAssembler(compressor=compressor)


async def main():
    with TemporaryDirectory() as folder:
        database = Path(folder) / "chat.sqlite3"
        db, log, profiles, stores, compressor, assembler = open_memory(database=database, gateway=FixtureGateway())
        uid = "u1"
        first = log.append(user_id=uid, role="user", content="I'm Mel.", timestamp="2026-04-01")
        create_profile(store=profiles, user_id=uid, first_message=first)
        stored = [first]
        for n in range(1, 21):
            day = f"2026-04-{n:02}"
            if n == 2:
                stored.append(log.append(user_id=uid, role="user", content="My play opens on June 2.", timestamp=day))
            elif n > 2:
                stored.append(log.append(user_id=uid, role="user", content=f"Rehearsal {n} finished.", timestamp=day))
            stored.append(log.append(user_id=uid, role="assistant", content="Thanks for the update!", timestamp=day))
        # After a turn, pass that turn (already in the log); the older turns are read from the log.
        # Here one call after the last turn summarizes the eligible prefix; a chat service
        # schedules this after every completed turn.
        await compressor.compress_context_background(user_id=uid, turn=stored[-2:])
        print("Summary:", log.get_latest_l1_aggregate(user_id=uid)["content"])
        assert len(profiles.load_profile(user_id=uid)[0]["records"]) == 2
        assert log.next_query_memory_batch(user_id=uid) is None
        log.append(user_id="u2", role="user", content="My play opens tomorrow.", timestamp="2026-04-21")

        # A new message: store it, then build the reply model's context in one call. Kinmem
        # searches this user's log itself and stores the message's search phrases as its index.
        question = log.append(user_id=uid, role="user", content="When is opening night?", timestamp="2026-04-21")
        reply = await assembler.assemble(user_id=uid, message=question)
        print(reply.text)
        assert [hit["id"] for hit in reply.hits][0] == stored[2]["id"]
        assert f"(db:{stored[2]['id']})" in reply.text and "tomorrow" not in reply.text
        assert "(compressed context)" in reply.text and reply.recent[-1]["id"] == stored[-1]["id"]
        db.close()

        # Reopen the database and read only the profile: the saved card alone supplies the date.
        db, log, profiles, stores, compressor, assembler = open_memory(database=database, gateway=FixtureGateway())
        result = await stores.for_user(user_id=uid).synthesize(question="When is opening night?", user_id=uid)
        assert "June 2" in result.context and "tomorrow" not in result.context
        assert any(span["kind"] == "curated" and span["source_ids"] == [stored[2]["id"]]
                   and "June 2" in result.context[span["start"]:span["end"]] for span in result.provenance)
        db.close()


if __name__ == "__main__":
    asyncio.run(main=main())
