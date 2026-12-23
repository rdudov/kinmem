"""Test the complete offline host and its failure boundaries."""

import asyncio
import json
from pathlib import Path
import runpy
import sqlite3

import pytest

from kinmem import ContextCompressor, MemorySettings, ModelReply, ProfileConflict, QueryMemoryStores, QueryMemorySynthesizer
from kinmem.search import rank_hits
from kinmem.window import source_id

from conftest import chat_log

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    return runpy.run_path(str(EXAMPLES / "sqlite_chat.py"))


def test_sqlite_chat(host):
    asyncio.run(host["main"]())


def records(log, uid="a"):
    return log.profiles.load_profile(uid)[0]["records"]


def queued(log):
    return log.db.execute("SELECT COUNT(*), COALESCE(SUM(failures), 0) FROM kinmem_batches").fetchone()


@pytest.mark.asyncio
async def test_failure_between_profile_write_and_acknowledgment_leaves_neither(host):
    """The profile change and the acknowledgment roll back together; the retry applies the edit once."""
    log = chat_log()
    calls = []

    class Gateway(host["FixtureGateway"]):
        async def complete(self, call):
            calls.append(call.purpose)
            return await super().complete(call)

    first = log.append("a", "user", "I'm Mel.", timestamp="2026-01-01")
    log.append("a", "assistant", "Hello!", timestamp="2026-01-01")
    log.append("a", "user", "My play opens on June 2.", timestamp="2026-01-02")
    host["create_profile"](log.profiles, "a", first)
    with pytest.raises(sqlite3.IntegrityError):
        host["create_profile"](log.profiles, "a", first)
    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    rows = log.get_messages_without_aggregate("a")
    log.save_l1_batch("a", "Summary", rows, None, False, update_memory=True, previous_originals=[])
    finish = log.finish_query_memory_batch

    def interrupt(user_id, batch, rows, publish):
        def interrupted_publish():
            publish()
            assert len(records(log)) == 2       # written, not yet committed
            raise RuntimeError("Simulated crash before the acknowledgment")
        return finish(user_id, batch, rows, interrupted_publish)

    log.finish_query_memory_batch = interrupt
    await store.update_from_compression("a", log)
    assert [r["id"] for r in records(log)] == ["intro"]
    assert tuple(queued(log)) == (1, 1)
    log.finish_query_memory_batch = finish
    with log.db:
        log.db.execute("UPDATE kinmem_batches SET retry_at=0")
    for _ in range(2):      # the second call finds no head and changes nothing
        await store.update_from_compression("a", log)
    assert len(records(log)) == 2 and tuple(queued(log)) == (0, 0)
    assert calls == ["memory_profile_update"] * 2
    log.db.close()


@pytest.mark.asyncio
async def test_changed_source_row_is_prepared_again_from_the_log(host):
    """A message edited while the writer runs is not published from its old text."""
    log = chat_log()
    first = log.append("a", "user", "I'm Mel.", timestamp="2026-01-01")
    log.append("a", "assistant", "Hello!", timestamp="2026-01-01")
    edited = log.append("a", "user", "My play opens on June 2.", timestamp="2026-01-02")
    host["create_profile"](log.profiles, "a", first)
    log.save_l1_batch("a", "Summary", log.get_messages_without_aggregate("a"), None, False,
                      update_memory=True, previous_originals=[])
    seen = []

    class Gateway:
        async def complete(self, call):
            message = json.loads(call.prompt)["new_messages"][2]
            seen.append(message["text"])
            if len(seen) == 1:
                with log.db:
                    log.db.execute("UPDATE kinmem_messages SET content=? WHERE id=?",
                                   ("My play opens on June 3.", edited["id"]))
            return ModelReply(json.dumps({"edits": [{
                "action": "add_record", "subject": "Mel", "field": "Opening night",
                "text": message["text"], "sources": [message["id"]]}]}))

    await QueryMemoryStores(Gateway(), log.profiles).for_user("a").update_from_compression("a", log)
    assert seen == ["My play opens on June 2.", "My play opens on June 3."]
    assert [r["value"] for r in records(log)][1:] == ["My play opens on June 3."]
    assert tuple(queued(log)) == (0, 0)
    log.db.close()


def test_source_must_match_owner_assistant_and_content(host):
    log = chat_log()
    msg = log.append("a", "user", "A note", timestamp="2026-02-01")
    assert source_id("a", "demo", msg) == msg["id"]
    assert source_id("b", "demo", msg) is None
    assert source_id("a", "other", msg) is None
    assert source_id("a", "demo", dict(msg, content="Changed")) is None
    log.db.close()


def test_previews_redact_inline_image_and_bound_the_body(host):
    log = chat_log()
    comp = ContextCompressor(log, host["FixtureGateway"](), "demo")
    image = "data:image/png;base64,abc123"
    body = "x" * 2000
    message = {"content": f"{image}\n[FILE CONTENT note]\n{body}\n[END FILE note]"}
    preview = comp._truncate_message_files(message)["content"]
    assert "abc123" not in preview and body not in preview
    assert "content truncated" in preview and body in message["content"]
    log.db.close()


@pytest.mark.asyncio
async def test_non_ascii_sources_round_trip_without_translation(host):
    # Generate distinct scripts to verify that storage and rendering preserve Unicode.
    value = "".join(map(chr, [0x410, 0x451, 0x1F680, 0x4E00, 0x301]))

    class Gateway:
        async def complete(self, call):
            assert value in call.prompt
            return ModelReply('{"record_ids":[],"histories":[]}')

    log = chat_log()
    host["create_profile"](log.profiles, "a", {"content": value, "id": 1, "role": "user", "timestamp": "2026-02-01"})
    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    memory = await store.synthesize("What did I say?", "a")
    assert value in memory.context
    assert memory.provenance[0]["source_ids"] == [1]
    log.db.close()


@pytest.mark.asyncio
async def test_a_held_handle_reads_a_recreated_profile_and_its_old_version_is_stale(host):
    class Gateway:
        async def complete(self, call):
            return ModelReply('{"record_ids":[],"histories":[]}')

    log = chat_log()
    host["create_profile"](log.profiles, "a", log.append("a", "user", "I'm Mel.", timestamp="2026-04-01"))
    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    assert "Mel" in (await store.synthesize("Who am I?", "a")).context
    payload, old_version = log.profiles.load_profile("a")
    with log.db:
        log.db.execute("DELETE FROM kinmem_profiles WHERE user_id='a'")
    with pytest.raises(LookupError):
        await store.synthesize("Who am I?", "a")
    rae = log.append("a", "user", "I'm Rae.", timestamp="2026-04-02")
    host["create_profile"](log.profiles, "a", rae)
    memory = await store.synthesize("Who am I?", "a")
    assert "Rae" in memory.context and "Mel" not in memory.context
    assert memory.provenance[0]["source_ids"] == [rae["id"]]
    with pytest.raises(ProfileConflict):
        log.profiles.save_profile("a", payload, old_version)
    assert "Rae" in json.dumps(stored(log))
    log.db.close()


@pytest.fixture
def pending(host):
    """A confirmed introduction followed by one new exchange in the queue."""
    log = chat_log()
    seed = log.append("a", "user", "I'm Mel.", timestamp="2026-04-01")
    host["create_profile"](log.profiles, "a", seed)
    log.append("a", "assistant", "Hello!", timestamp="2026-04-01")
    log.append("a", "user", "My play opens on June 2.", timestamp="2026-04-02")
    log.save_l1_batch("a", "Summary", log.get_messages_without_aggregate("a"), None, False,
                      update_memory=True, previous_originals=[])
    yield log
    log.db.close()


def stored(log, uid="a"):
    return log.profiles.load_profile(uid)[0]


def replace_profile(log, payload, uid="a"):
    with log.db:
        log.db.execute("UPDATE kinmem_profiles SET profile=?, version=version+1 WHERE user_id=?",
                       (json.dumps(payload), uid))


@pytest.mark.asyncio
async def test_profile_only_recall_needs_the_new_record(host, pending):
    log = pending
    store = QueryMemoryStores(host["FixtureGateway"](), log.profiles).for_user("a")
    await store.update_from_compression("a", log)

    class Selector:
        def __init__(self, select):
            self.select = select

        async def complete(self, call):
            assert call.purpose == "memory_query_select"
            cards = json.loads(call.prompt)["memory_store"]["records"]
            added, = [card for card in cards if card["id"] != "intro"]
            return ModelReply(json.dumps({"record_ids": [added["id"]] if self.select else [], "histories": []}))

    for select in (True, False):
        fresh = QueryMemoryStores(Selector(select), log.profiles).for_user("a")
        result = await fresh.synthesize("When is opening night?", "a")
        assert result.path == "synthesized" and "Mel" in result.context
        assert ("June 2" in result.context) == select
        spans = [s for s in result.provenance if "June 2" in result.context[s["start"]:s["end"]]]
        assert [(s["kind"], s["source_ids"]) for s in spans] == ([("curated", [3])] if select else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["", "```json", "```"])
async def test_restore_and_change_archived_record(pending, fence):
    from kinmem.profile_eviction import topic_id

    log = pending
    topic = {"records": [{"id": "date", "subject": "Mel", "field": "Opening night",
                          "value": "May 10", "status": "current", "dates": ["2026-03-05"],
                          "source_ids": ["db:77"]}], "tracks": []}
    key = topic_id(topic)
    payload, version = log.profiles.load_profile("a")
    payload["archive_topics"] = [{"id": key, "title": "Play", "dates": ["2026-03-05"]}]
    log.profiles.save_profile("a", payload, version, topics={key: topic})

    class Gateway:
        async def complete(self, call):
            data = json.loads(call.prompt)
            if call.purpose == "memory_archive_lookup":
                reply = {"archive_topic_ids": [key]}
            elif call.purpose == "memory_profile_update":
                target, = [r[0] for r in data["memory_store"]["records"] if r[2] == "Opening night"]
                reply = {"edits": [{"action": "change_record", "target": target, "text": "June 2",
                                    "sources": [data["new_messages"][2]["id"]]}]}
            else:
                raise AssertionError(call.purpose)
            content = json.dumps(reply)
            return ModelReply(f"{fence}\r\n{content}\r\n```" if fence else content)

    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    await store.update_from_compression("a", log)
    updated = stored(log)
    assert updated["archive_topics"] == []
    active, = [r for r in updated["records"] if r["id"] == "date"]
    old, = [r for r in updated["records"] if r.get("superseded_by") == "date"]
    assert active["value"] == "June 2" and active["source_ids"] == ["db:3"]
    assert old["value"] == "May 10" and old["status"] == "historical"
    assert log.db.execute("SELECT COUNT(*) FROM kinmem_batches").fetchone()[0] == 0


def make_ready(log):
    with log.db:
        log.db.execute("UPDATE kinmem_batches SET retry_at=0")


def queue_second_batch(log, text="I start rehearsals on May 3."):
    log.append("a", "user", text, timestamp="2026-04-03")
    log.save_l1_batch("a", "Summary 2", log.get_messages_without_aggregate("a"), None, False,
                      update_memory=True, previous_originals=[])


class Scripted:
    """Answers memory_profile_update with the next scripted reply, then adds a record from the last source."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def complete(self, call):
        self.calls.append(call.purpose)
        assert call.purpose == "memory_profile_update"
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return ModelReply(reply)
        source = json.loads(call.prompt)["new_messages"][-1]["id"]
        return ModelReply(json.dumps({"edits": [{"action": "add_record", "subject": "Mel", "field": "Next step",
                                                 "text": "Scripted fact", "sources": [source]}]}))


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["", '{"ids":[]}', '{"archive_topic_ids":null}',
                                  'prefix {"archive_topic_ids":[]}', '```json\n{"archive_topic_ids":[]}',
                                  '```json\n{"archive_topic_ids":[]}\n```\ntrailing text'])
async def test_invalid_archive_lookup_is_counted_and_never_calls_writer(pending, caplog, reply):
    log = pending
    payload = stored(log)
    payload["archive_topics"] = [{"id": "topic", "title": "Play"}]
    replace_profile(log, payload)
    calls = []

    class Gateway:
        async def complete(self, call):
            calls.append(call.purpose)
            return ModelReply(reply)

    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    for n in range(store.settings.max_failures - 1):
        make_ready(log)
        await store.update_from_compression("a", log)
        assert tuple(queued(log)) == (1, n + 1)
        assert log.next_query_memory_batch("a") is None
    make_ready(log)
    await store.update_from_compression("a", log)
    assert tuple(queued(log)) == (0, 0)
    assert calls == ["memory_archive_lookup"] * store.settings.max_failures
    assert caplog.text.count("archive_lookup_failed") == store.settings.max_failures
    assert stored(log) == payload


@pytest.mark.asyncio
async def test_a_full_profile_drops_the_batch_without_repeating_model_calls_and_the_queue_moves_on(host, pending):
    """Capacity counts as a failure: the head is dropped unwritten, and the next batch is processed."""
    log = pending
    snapshot = stored(log)
    events = []
    gateway = Scripted()
    store = QueryMemoryStores(gateway, log.profiles,
                              events=lambda *a, **k: events.append((a, k))).for_user("a")
    store.MAX_ACTIVE_STORE_BYTES = store._active_bytes(snapshot) + 60
    queue_second_batch(log)
    for _ in range(store.settings.max_failures):
        make_ready(log)
        await store.update_from_compression("a", log)
        assert stored(log) == snapshot
    assert gateway.calls == ["memory_profile_update"]       # retries on the same snapshot skip the model
    assert events == [
        (("memory.profile", "deferred"), {"batch_id": 1, "reason": "profile_capacity", "failures": 1, "counted": True}),
        (("memory.profile", "deferred"), {"batch_id": 1, "reason": "profile_capacity", "failures": 2, "counted": True}),
        (("memory.profile", "dropped"), {"batch_id": 1, "reason": "profile_capacity", "failures": 3,
                                         "message_ids": [1, 2, 3]}),
    ]
    assert tuple(queued(log)) == (1, 0)
    store.MAX_ACTIVE_STORE_BYTES = QueryMemorySynthesizer.MAX_ACTIVE_STORE_BYTES   # space was freed
    await store.update_from_compression("a", log)
    assert tuple(queued(log)) == (0, 0)
    assert [r["value"] for r in records(log)] == ["I'm Mel.", "Scripted fact"]
    assert [r["source_ids"] for r in records(log)][1] == ["db:4"]


@pytest.mark.asyncio
async def test_repeated_empty_replies_drop_the_batch_and_log_ids_without_text(host, pending, caplog):
    log = pending
    events = []
    gateway = Scripted(*[""] * 3)
    queue_second_batch(log)
    store = QueryMemoryStores(gateway, log.profiles, events=lambda *a, **k: events.append((a, k))).for_user("a")
    for _ in range(3):
        make_ready(log)
        await store.update_from_compression("a", log)
    assert [r["value"] for r in records(log)] == ["I'm Mel."]          # the dropped batch left no trace
    assert events[-1] == (("memory.profile", "dropped"),
                          {"batch_id": 1, "reason": "empty_reply", "failures": 3, "message_ids": [1, 2, 3]})
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert [r.getMessage() for r in warnings] == [
        "Query-memory batch 1 deferred, failure 1 of 3: empty_reply",
        "Query-memory batch 1 deferred, failure 2 of 3: empty_reply",
        "Query-memory batch 1 dropped after 3 failures: empty_reply; messages [1, 2, 3]",
    ]
    await store.update_from_compression("a", log)                       # the next batch is processed at once
    assert tuple(queued(log)) == (0, 0)
    assert [r["value"] for r in records(log)] == ["I'm Mel.", "Scripted fact"]
    texts = [row["content"] for row in log.rows("SELECT content FROM kinmem_messages")]
    for text in texts:
        assert text not in caplog.text and text not in repr(events)


@pytest.mark.asyncio
async def test_success_after_failures_publishes_and_the_next_batch_starts_from_zero(pending):
    """Failures belong to a batch: a published batch takes its count with it."""
    log = pending
    gateway = Scripted("", "not json")
    store = QueryMemoryStores(gateway, log.profiles).for_user("a")
    for n in (1, 2):
        make_ready(log)
        await store.update_from_compression("a", log)
        assert tuple(queued(log)) == (1, n)
    queue_second_batch(log)
    make_ready(log)
    await store.update_from_compression("a", log)
    assert tuple(queued(log)) == (1, 0)
    assert [r["value"] for r in records(log)] == ["I'm Mel.", "Scripted fact"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, reason", [
    ("", "empty_reply"),
    ("   \n", "empty_reply"),
    ('{"edits": [', "unparsable"),
    ('["edits"]', "unparsable"),
    ('{"edits":[{"action":"correct_event","target":"missing","text":"x","sources":["db:3"]}]}',
     "invalid_edit:unknown_event"),
    ('{"edits":[{"action":"add_record","subject":"Mel","field":"Play","text":"x","sources":["db:2"]}]}',
     "invalid_edit:source"),
    ('{"edits":[],"note":""}', "invalid_edit:reply_shape"),
    (RuntimeError("provider exploded"), "unexpected_error"),
])
async def test_each_failure_is_deferred_with_its_reason_code(pending, caplog, reply, reason):
    log = pending
    events = []
    store = QueryMemoryStores(Scripted(reply), log.profiles,
                              events=lambda *a, **k: events.append((a, k))).for_user("a")
    await store.update_from_compression("a", log)
    assert events == [(("memory.profile", "deferred"),
                       {"batch_id": 1, "reason": reason, "failures": 1, "counted": True})]
    assert f"failure 1 of 3: {reason}" in caplog.text
    assert ("(RuntimeError)" in caplog.text) == (reason == "unexpected_error")
    assert "provider exploded" not in caplog.text
    assert tuple(queued(log)) == (1, 1)


@pytest.mark.asyncio
async def test_an_unloadable_profile_counts_against_the_batch(pending):
    log = pending
    events = []
    store = QueryMemoryStores(Scripted(), log.profiles,
                              events=lambda *a, **k: events.append((a, k))).for_user("a")
    replace_profile(log, {"records": [], "core_ids": []})
    with pytest.raises(ValueError):     # the compaction check that follows meets the same profile
        await store.update_from_compression("a", log)
    assert events[0][1]["reason"] == "profile_unavailable" and tuple(queued(log)) == (1, 1)


@pytest.mark.asyncio
async def test_max_failures_is_a_setting(pending):
    log = pending
    store = QueryMemoryStores(Scripted(""), log.profiles, settings=MemorySettings(max_failures=1)).for_user("a")
    await store.update_from_compression("a", log)
    assert tuple(queued(log)) == (0, 0) and [r["value"] for r in records(log)] == ["I'm Mel."]


@pytest.mark.asyncio
@pytest.mark.parametrize("failures, max_failures", [(3, 3), (5, 3), (2, 1)])
async def test_a_head_already_at_max_failures_is_dropped_without_another_attempt(pending, caplog, failures,
                                                                                 max_failures):
    """A stored count at or above the limit, also after max_failures was lowered, drops the head unprepared."""
    log = pending
    snapshot = stored(log)
    with log.db:
        log.db.execute("UPDATE kinmem_batches SET failures=?", (failures,))
    queue_second_batch(log)
    events = []
    gateway = Scripted()        # would publish "Scripted fact" if it were asked
    store = QueryMemoryStores(gateway, log.profiles, settings=MemorySettings(max_failures=max_failures),
                              events=lambda *a, **k: events.append((a, k))).for_user("a")
    await store.update_from_compression("a", log)
    assert gateway.calls == [] and stored(log) == snapshot
    assert events == [(("memory.profile", "dropped"),
                       {"batch_id": 1, "reason": "failures_exhausted", "failures": failures,
                        "message_ids": [1, 2, 3]})]
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        f"Query-memory batch 1 dropped after {failures} failures: failures_exhausted; messages [1, 2, 3]"]
    await store.update_from_compression("a", log)       # the following head proceeds as usual
    assert gateway.calls == ["memory_profile_update"] and tuple(queued(log)) == (0, 0)
    assert [r["value"] for r in records(log)] == ["I'm Mel.", "Scripted fact"]
    assert [r["source_ids"] for r in records(log)][1] == ["db:4"]


@pytest.mark.asyncio
async def test_context_only_survives_summary_search_and_deduplication(host, pending):
    log = pending
    log.db.execute("UPDATE kinmem_messages SET memory_context_only=1 WHERE id=3")
    row, = rank_hits(log.search_messages("a", ["play"]), ["play"])
    calls = {}

    class Gateway:
        async def complete(self, call):
            calls[call.purpose] = call
            if call.purpose == "memory_query_select":
                return ModelReply('{"record_ids":[],"histories":[]}')
            return ModelReply("Note")

    compressor = ContextCompressor(log, Gateway(), log.assistant_id)
    prepared = compressor._format_messages_for_compression(log.rows("SELECT * FROM kinmem_messages ORDER BY id"))
    assert "User: I'm Mel." in prepared and "Assistant: Hello!" in prepared
    assert "Context only (unattributed): My play opens" in prepared
    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    hits = [dict(row, id=10), dict(row, id=9, memory_context_only=False)]
    await store.synthesize("When?", "a", raw_fragments=hits,
                           recent_fragments=[dict(hits[0], memory_context_only=False)])
    rows = json.loads(calls["memory_raw_compact"].prompt)["conversation_history"]
    assert [r["id"] for r in rows] == ["db:9", "db:10"]
    assert "context_only" not in rows[0] and rows[1]["context_only"] is True
    assert rows[1]["match_rank"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    '```json\n{"edits":[]}\n```\n```json\n{"edits":[]}\n```',
    '```json\n{"edits":[{}],"edits":[]}\n```',
    '```json\n{"edits":[{"action":"remove_record","target":"intro","sources":["db:3"]}]}\n```',
    'Here is the result: {"edits":[]}',
    '{"edits":[]} Done.',
])
async def test_invalid_writer_replies_do_not_acknowledge_the_batch(pending, reply):
    log = pending
    before = stored(log)

    class Gateway:
        async def complete(self, call):
            assert call.purpose == "memory_profile_update"
            return ModelReply(reply)

    store = QueryMemoryStores(Gateway(), log.profiles).for_user("a")
    await store.update_from_compression("a", log)
    assert log.db.execute("SELECT failures FROM kinmem_batches").fetchone()[0] == 1
    assert before == stored(log)


def test_seed_rejects_context_only_user_message(host):
    log = chat_log()
    with pytest.raises(ValueError):
        host["create_profile"](log.profiles, "a", {"role": "user", "memory_context_only": True})
    assert log.profiles.load_profile("a") is None
    log.db.close()
