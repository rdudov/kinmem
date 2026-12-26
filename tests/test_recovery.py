"""Recovery on the public FIFO API with a controllable host clock."""

import asyncio
import json
import sqlite3

import pytest

from kinmem import MemorySettings, ModelFailure, ModelReply, ProfileWriteRefused, QueryMemorySynthesizer

from conftest import chat_log


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class FixtureGateway:
    def __init__(self, respond):
        self.respond = respond
        self.calls = []

    async def complete(self, call):
        self.calls.append(call)
        return self.respond(call)


def seed(log, *, timeline=(), pad="", user="u"):
    intro = log.append(user, "user", "I'm Casey.", timestamp="2026-01-01")
    log.profiles.create_profile(user, {
        "core_ids": ["core"], "records": [
            {"id": "core", "subject": "Casey", "field": "name", "value": "I'm Casey." + pad,
             "status": "current", "dates": ["2026-01-01"], "source_ids": [f"db:{intro['id']}"]}],
        "tracks": [{"id": "track", "title": "Community garden", "timeline": list(timeline)}],
    })


def enqueue(log, text="The workshop starts on Friday.", *, date="2026-02-02", additional=None):
    source = log.append("u", "user", text, timestamp=date)
    sources = [source]
    if additional is not None:
        sources.append(log.append("u", "user", additional, timestamp="2026-02-03"))
    log.save_l1_batch("u", "A scheduling detail", sources, None, False, update_memory=True, previous_originals=[])
    return f"db:{source['id']}"


def add_detail(call):
    source = json.loads(call.prompt)["new_messages"][0]
    return ModelReply(json.dumps({"edits": [{"action": "add_record", "subject": "Workshop", "field": "Schedule",
                                            "text": source["text"], "sources": [source["id"]]}]}))


@pytest.fixture
def ready():
    log = chat_log()
    log.clock = Clock()
    seed(log)
    yield log
    log.db.close()


@pytest.mark.parametrize("case", ["exact", "fenced", "different", "many", "damaged", "duplicate", "cut"])
async def test_date_repair_requires_one_exact_matching_source_and_complete_unique_json(ready, case):
    source = enqueue(ready, additional="Another date was mentioned." if case == "many" else None)

    def respond(call):
        request = json.loads(call.prompt)
        edits = [{"action": "append_event", "text": "Workshop starts on Friday.",
                  "target": request["memory_store"]["tracks"][0]["id"],
                  "date": "2026-02-02", "sources": [message["id"] for message in request["new_messages"]]}]
        if case == "different":
            edits[0]["date"] = "2026-02-03"
        if case == "damaged":
            exact, = edits[0]["sources"]
            edits[0]["sources"] = [("b" if exact[0] != "b" else "d") + exact[1:]]
        body = json.dumps({"edits": edits})
        if case == "fenced":
            body = f"```json\n{body}\n```"
        if case == "duplicate":
            body = body.replace('"date":', '"date":"2026-02-03","date":')
        return ModelReply(body, truncated=case == "cut")

    gateway = FixtureGateway(respond)
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway)
    result = await synth.drain_query_memory("u", ready)
    profile, _ = ready.profiles.load_profile("u")
    timeline = profile["tracks"][0]["timeline"]
    assert result.calls == len(gateway.calls) == 1
    if case in {"exact", "fenced"}:
        event, = timeline
        assert (event["date"], event["source_ids"], event["event"]) == (
            "2026-02-02", [source], "Workshop starts on Friday.")
        assert result.outcomes[0].status == "written"
    else:
        assert timeline == []
        assert result.outcomes[0].failures == 1
        assert result.outcomes[0].reason == ("unparsable" if case in {"duplicate", "cut"} else "invalid_edit:operation")


async def test_valid_empty_edits_acknowledge_but_empty_text_counts_as_failure(ready):
    enqueue(ready)
    enqueue(ready, "Another detail.")
    balance = iter([ModelReply('{"edits": []}'), ModelReply("")])
    synth = QueryMemorySynthesizer(ready.profiles, "u", FixtureGateway(lambda call: next(balance)))
    profile = ready.profiles.load_profile("u")
    result = await synth.drain_query_memory("u", ready)
    assert [(outcome.status, outcome.reason) for outcome in result.outcomes] == [
        ("acknowledged", None), ("deferred", "empty_reply")]
    assert result.queue.pending == 1 and result.queue.retry_at == ready.clock() + ready.retry_seconds
    assert ready.profiles.load_profile("u") == profile


async def test_three_real_capacity_failures_drop_only_the_head_and_keep_the_tail_paused(ready):
    enqueue(ready)
    tail = enqueue(ready, "The booking is confirmed.")
    gateway = FixtureGateway(add_detail)
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway)
    profile, _ = ready.profiles.load_profile("u")
    synth.MAX_ACTIVE_STORE_BYTES = synth._active_bytes(profile) + 35
    for failures in (1, 2, 3):
        result = await synth.drain_query_memory("u", ready)
        assert result.outcomes[0].failures == failures and result.queue.pause.reason == "profile_capacity"
        ready.clock.now = result.queue.retry_at
        if failures < 3:
            synth.MAX_ACTIVE_STORE_BYTES += 1  # measurable change, still too little room for this edit
    assert result.outcomes[0].status == "dropped" and result.queue.pending == 1
    same = await synth.drain_query_memory("u", ready)
    assert same.calls == 0 and same.queue.pending == 1 and same.queue.pause.checks == 3
    synth.MAX_ACTIVE_STORE_BYTES += 500
    ready.clock.now = same.queue.retry_at
    assert (await synth.drain_query_memory("u", ready)).outcomes[0].status == "written"
    assert ready.profiles.load_profile("u")[0]["records"][-1]["source_ids"] == [tail]


async def test_busy_and_cancellation_leave_the_head_untouched(ready):
    enqueue(ready)
    entering = asyncio.Event()
    release = asyncio.Event()

    class Waiting:
        async def complete(self, call):
            entering.set()
            await release.wait()
            return add_detail(call)

    synth = QueryMemorySynthesizer(ready.profiles, "u", Waiting())
    pending = asyncio.create_task(synth.drain_query_memory("u", ready))
    await entering.wait()
    assert (await synth.drain_query_memory("u", ready)).stop == "busy"
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert ready.next_query_memory_batch("u")[0]["failures"] == 0
    release.set()
    assert (await synth.drain_query_memory("u", ready)).outcomes[0].status == "written"


async def test_sqlite_busy_at_commit_does_not_consume_failure(tmp_path):
    path = tmp_path / "lock.sqlite"
    log = chat_log(path)
    other = sqlite3.connect(path)
    try:
        log.db.execute("PRAGMA busy_timeout=0")
        seed(log)
        enqueue(log)
        synth = QueryMemorySynthesizer(log.profiles, "u", FixtureGateway(add_detail))
        other.execute("BEGIN IMMEDIATE")
        busy = await synth.drain_query_memory("u", log)
        assert busy.stop == "busy" and busy.queue.pending == 1
        other.rollback()
        result = await synth.drain_query_memory("u", log)
        assert result.outcomes[0].status == "written" and result.outcomes[0].failures == 0
    finally:
        other.close()
        log.db.close()


async def test_time_and_batch_limits_at_public_entry_point(ready):
    enqueue(ready)
    enqueue(ready, "Take the tram.")
    elapsed = Clock()

    def slow(call):
        elapsed.now += 3
        return add_detail(call)

    gateway = FixtureGateway(slow)
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway, monotonic=elapsed)
    result = await synth.drain_query_memory("u", ready, max_seconds=2)
    assert result.stop == "time_limit" and result.calls == 1 and result.queue.pending == 2
    assert ready.next_query_memory_batch("u")[0]["failures"] == 0
    result = await synth.drain_query_memory("u", ready, max_seconds=5, max_batches=1)
    assert result.stop == "batch_limit" and result.calls == 1 and result.queue.pending == 1


async def test_dependency_in_required_archive_read_does_not_call_writer(ready):
    enqueue(ready)
    payload, version = ready.profiles.load_profile("u")
    payload["archive_topics"] = [{"id": "a-test", "title": "Old notes"}]
    ready.profiles.save_profile("u", payload, version)
    gateway = FixtureGateway(lambda call: ModelReply("", failure=ModelFailure("provider_network")))
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway)
    result = await synth.drain_query_memory("u", ready)
    assert result.queue.pause.reason == "provider_network"
    assert [call.purpose for call in gateway.calls] == ["memory_archive_lookup"]
    assert ready.next_query_memory_batch("u") is None
    assert ready.db.execute("SELECT failures FROM kinmem_batches").fetchone() == (0,)


async def test_host_can_refuse_publication_and_retry_without_owning_library_capacity(ready, monkeypatch):
    enqueue(ready)
    gateway = FixtureGateway(add_detail)
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway, settings=MemorySettings(max_failures=1))
    save = ready.profiles.save_profile

    def refuse(*args, **kwargs):
        save(*args, **kwargs)
        raise ProfileWriteRefused

    before = ready.profiles.load_profile("u")
    with monkeypatch.context() as patch:
        patch.setattr(ready.profiles, "save_profile", refuse)
        paused = await synth.drain_query_memory("u", ready)
        assert paused.queue.pause.reason == "host_write_refused" and paused.outcomes[0].failures == 0
        assert ready.profiles.load_profile("u") == before and paused.queue.pending == 1
    ready.clock.now = paused.queue.retry_at
    assert (await synth.drain_query_memory("u", ready)).outcomes[0].status == "written"


async def test_legacy_queue_does_not_guess_at_no_ready_head(ready):
    class LegacyQueue:
        assistant_id = ready.assistant_id
        next_query_memory_batch = ready.next_query_memory_batch
        finish_query_memory_batch = ready.finish_query_memory_batch
        defer_query_memory_batch = ready.defer_query_memory_batch

    legacy = LegacyQueue()
    synth = QueryMemorySynthesizer(ready.profiles, "u", FixtureGateway(add_detail))
    assert (await synth.drain_query_memory("u", legacy)).stop == "no_ready"
    enqueue(ready)
    batch, _ = ready.next_query_memory_batch("u")
    ready.defer_query_memory_batch("u", batch["token"], count_failure=False)
    result = await synth.drain_query_memory("u", legacy)
    assert result.stop == "no_ready" and result.queue.pending is None and result.calls == 0


async def test_offline_archive_compaction_and_recovery_example(capsys):
    import runpy
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "examples" / "recover_memory.py"
    await runpy.run_path(str(example))["main"]()
    output = capsys.readouterr().out
    assert "Archive: recalled an original card and its source" in output
    assert "Compaction: published the pending correction" in output
    assert "Capacity: 1 pending" in output
    assert "Recovery: published the pending correction" in output


@pytest.mark.parametrize("protected", [False, True])
async def test_real_active_limit_archives_movable_rows_but_pauses_for_protected_rows(ready, protected):
    payload, version = ready.profiles.load_profile("u")
    for number in range(324 if protected else 342):
        original = ready.append("u", "user", "A note about an older outing.", timestamp="2026-01-03")
        row = {
            "id": f"card-{number}", "subject": f"Outing {number // 6}", "field": f"Detail {number}",
            "status": "current", "dates": ["2026-01-03"], "source_ids": [f"db:{original['id']}"],
            "value": "A note about an older outing. " * 11,
        }
        if protected:
            row["corrected_on"] = "2026-01-03"
        payload["records"].append(row)
    size = lambda: len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    extra, remainder = divmod(179_974 - size(), len(payload["records"]) - 1)
    assert extra >= 0
    for i, row in enumerate(payload["records"][1:]):
        row["value"] += "x" * (extra + (i < remainder))
        assert len(row["value"]) <= 500
    assert size() == 179_974
    ready.profiles.save_profile("u", payload, version)
    source = enqueue(ready)

    def respond(call):
        if call.purpose == "memory_profile_update":
            return add_detail(call)
        if call.purpose == "memory_profile_eviction":
            # Safe deterministic archive fallback when ranking is unavailable.
            return ModelReply("", failure=ModelFailure("provider_network"))
        pytest.fail(call.purpose)

    gateway = FixtureGateway(respond)
    synth = QueryMemorySynthesizer(ready.profiles, "u", gateway)
    result = await synth.drain_query_memory("u", ready)
    after, _ = ready.profiles.load_profile("u")
    if protected:
        assert result.queue.pause.reason == "profile_capacity" and result.queue.pending == 1
        assert result.calls == 1 and after == payload
    else:
        assert result.outcomes[0].status == "written" and result.calls == 2
        assert result.queue.pending == 0 and after["records"][-1]["source_ids"] == [source]
        keys = [topic["id"] for topic in after["archive_topics"]]
        archived = [row for topic in ready.profiles.load_topics("u", keys).values() for row in topic["records"]]
        assert archived and all(row in payload["records"] for row in archived)
        assert len(after["records"]) + len(archived) == len(payload["records"]) + 1
