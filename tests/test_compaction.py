"""History compaction against a profile that changes while the model answers."""

import json

import pytest

from kinmem import ModelReply, QueryMemoryStores

from conftest import profile_store


def profile(successor):
    record = {"subject": "User", "field": "location", "value": "Leeds", "status": "current",
              "dates": ["2026-01-01"], "source_ids": ["db:1"]}
    records = [{**record, "id": "core"}, {**record, "id": "h", "status": "historical",
                                          "superseded_by": successor}]
    if successor == "r":
        records.append({**record, "id": "r"})
    timeline = [{"id": f"t-e{i}", "date": f"2026-01-{i + 1:02d}", "source_ids": [f"db:{i + 10}"],
                 "event": f"The user walked the long riverside path in Leeds, outing number {i}."}
                for i in range(24)]
    return {"core_ids": ["core"], "records": records,
            "tracks": [{"id": "t", "title": "Home", "timeline": timeline}]}


def rewrite(profiles, payload):
    """Another writer replaces the profile."""
    profiles.save_profile("u", payload, profiles.load_profile("u")[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [False, True])
async def test_compaction_keeps_events_that_became_successors_meanwhile(redirect):
    profiles = profile_store(profile("r"))
    store = QueryMemoryStores(None, profiles).for_user("u")
    store.MAX_ACTIVE_STORE_BYTES = store._active_bytes(profile("r"))

    class Gateway:
        async def complete(self, call):
            assert call.purpose == "memory_history_compaction"
            if redirect:
                # A writer removes record r and points its predecessor at an
                # unchanged event that this compaction is about to replace.
                rewrite(profiles, profile("t-e0"))
            chunks = json.loads(call.prompt)["chunks"]
            return ModelReply(json.dumps({"summaries": [
                {"chunk": chunk["chunk"], "text": "The user often walked by the river."} for chunk in chunks
            ]}))

    store.gateway = Gateway()
    report = await store.compact_histories()
    stored = profiles.load_profile("u")[0]
    event_ids = {event["id"] for event in stored["tracks"][0]["timeline"]}
    successor = {row["id"]: row for row in stored["records"]}["h"]["superseded_by"]
    assert successor in event_ids or successor in {row["id"] for row in stored["records"]}
    if redirect:
        assert report["status"] == "rejected" and report["rejected_tracks"] == 1
        assert "t-e0" in event_ids
    else:
        assert report["status"] == "compacted" and report["compacted_tracks"] == 1
        assert "t-e0" not in event_ids
