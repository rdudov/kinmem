"""Run three offline SQLite examples of archival, history compaction and queue recovery."""

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing

from kinmem import ModelReply, QueryMemorySynthesizer, SQLiteConversationLog, SQLiteProfileStore


USER = "casey"
DETAIL = "The workshop moved to Friday."


class FixtureModels:
    """Fixed fictional responses. Only the application advances the example clock."""

    def __init__(self):
        self.allow_summary = True
        self.archive_topic = None

    async def complete(self, call):
        if call.purpose == "memory_profile_update":
            source = json.loads(call.prompt)["new_messages"][0]["id"]
            answer = {"edits": [{"action": "add_record", "subject": "Workshop", "field": "Schedule",
                                 "text": DETAIL, "sources": [source]}]}
        elif call.purpose == "memory_profile_eviction":
            answer = {"order": []}  # let the library use its built-in age order
        elif call.purpose == "memory_profile_eviction_titles":
            blocks = json.loads(call.prompt)["blocks"]
            answer = {"titles": [{"block": block["block"], "title": f"Earlier outing {i}"}
                                 for i, block in enumerate(blocks, 1)]}
        elif call.purpose == "memory_query_select":
            answer = {"record_ids": [], "histories": [], "archive_topic_ids": [self.archive_topic]}
        elif call.purpose == "memory_archive_select":
            row = json.loads(call.prompt)["records"][0]
            answer = {"record_ids": [row["id"]], "histories": []}
        elif call.purpose == "memory_history_compaction":
            chunks = json.loads(call.prompt)["chunks"]
            answer = {"summaries": [
                {"chunk": chunk["chunk"], "text": "Casey walked the north path and checked the garden beds."}
                for chunk in chunks
            ] if self.allow_summary else []}
        else:
            raise AssertionError(call.purpose)
        return ModelReply(json.dumps(answer))


def append(log, text, day):
    return log.append(USER, "user", text, timestamp=f"2026-03-{day:02}")


def enqueue(log):
    source = append(log, DETAIL, 30)
    log.save_l1_batch(USER, "The workshop schedule changed", [source], None, False,
                      update_memory=True, previous_originals=[])
    return f"db:{source['id']}"


def card(log, key, subject, value, day, *, corrected=False):
    row = append(log, value, day)
    return {"id": key, "subject": subject, "field": "Detail", "value": value,
            "dates": [row["timestamp"]], "source_ids": [f"db:{row['id']}"], "status": "current",
            **({"corrected_on": row["timestamp"]} if corrected else {})}


async def archive():
    """Commit an update near the active limit, then recall an archived fact with its source."""
    class DemoProfile(QueryMemorySynthesizer):
        MAX_ACTIVE_STORE_BYTES = 12_000

    with closing(sqlite3.connect(":memory:")) as db:
        log, profiles = SQLiteConversationLog(db, "garden"), SQLiteProfileStore(db, "garden")
        core = card(log, "core", "Casey", "A member of the community garden.", 1)
        old = [card(log, f"outing-{i}", f"Outing group {i // 6}",
                    f"The outing used trail {i}. " + "Casey brought a map of the area. " * 11, i + 2)
               for i in range(24)]
        profiles.create_profile(USER, {"core_ids": ["core"], "records": [core, *old], "tracks": []})
        models = FixtureModels()
        writer = DemoProfile(profiles, USER, models)
        source = enqueue(log)

        result = await writer.drain_query_memory(USER, log)
        assert [outcome.status for outcome in result.outcomes] == ["written"]
        profile, _ = profiles.load_profile(USER)
        assert profile["records"][-1]["source_ids"] == [source]
        models.archive_topic = profile["archive_topics"][0]["id"]
        original = profiles.load_topics(USER, [models.archive_topic])[models.archive_topic]["records"][0]
        assert original in old and original not in profile["records"]

        recalled = await writer.synthesize("What happened on an earlier outing?", USER)
        source_id = int(original["source_ids"][0][3:])
        assert original["value"] in recalled.context
        assert any(source_id in span["source_ids"] for span in recalled.provenance)
        print(f"Archive: recalled an original card and its source db:{source_id}.")


async def histories(*, paused):
    """The same write path archives old events to make room for a pending correction."""
    now = 100.0

    with closing(sqlite3.connect(":memory:")) as db:
        log = SQLiteConversationLog(db, "garden", clock=lambda: now)
        profiles = SQLiteProfileStore(db, "garden")
        core = card(log, "core", "Casey", "The current workshop coordinator is Casey.", 1, corrected=True)
        timeline = []
        for day in range(1, 25):
            text = "Casey walked the north path and checked the garden beds before going home."
            row = append(log, text, day)
            timeline.append({"id": f"walk-{day}", "event": text, "date": row["timestamp"],
                             "source_ids": [f"db:{row['id']}"]})
        seed = {"core_ids": ["core"], "records": [core],
                "tracks": [{"id": "garden-walks", "title": "North path", "timeline": timeline}]}

        class DemoProfile(QueryMemorySynthesizer):
            # Leave only a little free space to make the capacity path visible.
            MAX_ACTIVE_STORE_BYTES = len(json.dumps(seed, separators=(",", ":")).encode()) + 40

        profiles.create_profile(USER, seed)
        models = FixtureModels()
        models.allow_summary = not paused
        writer = DemoProfile(profiles, USER, models)
        source = enqueue(log)
        result = await writer.drain_query_memory(USER, log)

        if paused:
            assert result.queue.pending == 1 and result.queue.pause.reason == "profile_capacity"
            assert result.outcomes[0].failures == 1
            assert profiles.load_profile(USER)[0] == seed
            print(f"Capacity: {result.queue.pending} pending, suspended until a check at {result.queue.retry_at:.0f}.")

            # An application can arrange maintenance separately. Valid summaries are now available.
            models.allow_summary = True
            maintenance = await writer.compact_histories()
            assert maintenance["status"] == "compacted"
            # The host schedules this wake. No chat turn is appended and no retry timestamp is reset.
            now = result.queue.retry_at
            result = await writer.drain_query_memory(USER, log)
        else:
            assert result.calls == 3 and result.outcomes[0].recovered_space

        assert [outcome.status for outcome in result.outcomes] == ["written"]
        profile, _ = profiles.load_profile(USER)
        assert profile["records"][0] == core
        assert profile["records"][-1]["source_ids"] == [source]
        active = profile["tracks"][0]["timeline"]
        assert active[-8:] == timeline[-8:]
        # The reference store keeps the replaced events in SQLite. Inspect the archive for the demo.
        originals = [event for entry, in db.execute("SELECT entry FROM kinmem_compacted_events")
                     for event in json.loads(entry)["replaced"]]
        assert originals == timeline[:-8]
        assert [source for event in active[:-8] for source in event["source_ids"]] == [
            source for event in originals for source in event["source_ids"]
        ]
        ids = [int(source[3:]) for event in originals for source in event["source_ids"]]
        assert [row["content"] for row in log.get_messages_by_ids(USER, ids)] == [event["event"] for event in originals]
        label = "Recovery" if paused else "Compaction"
        print(f"{label}: published the pending correction from {source}; preserved {len(originals)} original events.")


async def main():
    await archive()
    await histories(paused=False)
    await histories(paused=True)


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    asyncio.run(main())
