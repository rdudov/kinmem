"""Start with a real source, select memory for one reply, inspect the citations."""

import asyncio
import sqlite3

from kinmem import ModelCall, ModelReply, QueryMemoryStores, SQLiteProfileStore


def create_profile(store: SQLiteProfileStore, user_id: str, first_message: dict) -> None:
    """Seed a user's profile from a user-confirmed introduction. Never overwrite one."""
    if first_message["role"] != "user" or first_message.get("memory_context_only"):
        raise ValueError("An introduction must come from the user")
    profile = {
        "core_ids": ["intro"],
        "records": [{
            "id": "intro", "subject": "User", "field": "Introduction",
            "value": first_message["content"], "status": "current",
            "dates": [first_message["timestamp"][:10]],
            "source_ids": [f"db:{first_message['id']}"],
        }],
        "tracks": [],
    }
    store.create_profile(user_id=user_id, profile=profile)


class DemoGateway:
    """Fixed replies make the example deterministic and require no network."""

    async def complete(self, call: ModelCall) -> ModelReply:
        if call.purpose == "memory_query_select":
            return ModelReply(content='{"record_ids":["intro"],"histories":[]}')
        if call.purpose == "memory_raw_compact":
            return ModelReply(content="Sam booked the night train for Friday (db:2).")
        raise ValueError(call.purpose)


async def main():
    # Profiles live in the host's database; an in-memory one keeps the demo disposable.
    db = sqlite3.connect(database=":memory:")
    store = SQLiteProfileStore(connection=db, assistant_id="demo")
    introduction = {"id": 1, "role": "user", "timestamp": "2026-03-04", "content": "Please call me Sam."}
    create_profile(store=store, user_id="u1", first_message=introduction)
    stores = QueryMemoryStores(gateway=DemoGateway(), store=store)
    assert stores.for_user(user_id="u2") is None
    # The host searches only this user's messages.
    hits = [{"id": 2, "timestamp": "2026-03-07", "role": "user",
             "content": "I booked the night train for Friday."}]
    memory = await stores.for_user(user_id="u1").synthesize(
        question="Was it Friday or Saturday?", user_id="u1", raw_fragments=hits,
    )
    print(memory.context)
    print("Message IDs:", [s["source_ids"] for s in memory.provenance])
    assert {1, 2} == {i for span in memory.provenance for i in span["source_ids"]}
    db.close()


if __name__ == "__main__":
    asyncio.run(main=main())
