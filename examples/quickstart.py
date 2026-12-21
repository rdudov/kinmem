"""Start with a real source, select memory for one reply, inspect the citations."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from kinmem import ModelCall, ModelReply, QueryMemoryStores


def create_profile(path: Path, first_message: dict) -> None:
    """Seed a private profile from a user-confirmed introduction. Never overwrite one."""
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
    # The host owns the path. Create a dedicated, private folder for each user.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(profile, file, ensure_ascii=False)


class DemoGateway:
    """Fixed replies make the example deterministic and require no network."""

    async def complete(self, call: ModelCall) -> ModelReply:
        if call.purpose == "memory_query_select":
            return ModelReply('{"record_ids":["intro"],"histories":[]}')
        if call.purpose == "memory_raw_compact":
            return ModelReply("Sam booked the night train for Friday (db:2).")
        raise ValueError(call.purpose)


async def main():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "account-1" / "profile.json"
        create_profile(path, {"id": 1, "role": "user", "timestamp": "2026-03-04",
                              "content": "Please call me Sam."})
        stores = QueryMemoryStores(DemoGateway(), user_store_paths={"u1": str(path)})
        assert stores.for_user("u2") is None
        # The host searches only this user's messages.
        hits = [{"id": 2, "timestamp": "2026-03-07", "role": "user",
                 "content": "I booked the night train for Friday."}]
        memory = await stores.for_user("u1").synthesize(
            "Was it Friday or Saturday?", "u1", raw_fragments=hits,
        )
        print(memory.context)
        print("Message IDs:", [s["source_ids"] for s in memory.provenance])
        assert {1, 2} == {i for span in memory.provenance for i in span["source_ids"]}


if __name__ == "__main__":
    asyncio.run(main())
