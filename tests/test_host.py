"""Test the complete offline host and its failure boundaries."""

import asyncio
import json
from pathlib import Path
import runpy

import pytest

from kinmem import ContextCompressor, ModelReply, QueryMemoryStores
from kinmem.window import source_id

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    return runpy.run_path(str(EXAMPLES / "sqlite_chat.py"))


def test_sqlite_chat(host):
    asyncio.run(host["main"]())


@pytest.mark.asyncio
async def test_profile_survives_queue_rollback(host, tmp_path):
    """Simulate an interruption after JSON replacement and before SQL commit."""
    log = host["ChatLog"]()
    gateway = host["FixtureGateway"]()
    path = tmp_path / "store.json"
    first = log.append("a", "2026-01-01", "user", "I'm Mel.")
    log.append("a", "2026-01-01", "assistant", "Hello!")
    log.append("a", "2026-01-02", "user", "My play opens on June 2.")
    host["create_profile"](path, first)
    with pytest.raises(FileExistsError):
        host["create_profile"](path, first)
    store = QueryMemoryStores(gateway, user_store_paths={"a": str(path)}).writer_for_user("a")
    rows = log.get_messages_without_aggregate("a")
    log.save_l1_batch("a", "Summary", rows, None, False, update_memory=True, previous_originals=[])
    finish = log.finish_query_memory_batch

    def interrupt(*args, **kwargs):
        def interrupted_publish():
            args[3]()
            raise RuntimeError("Simulated rollback")
        finish(*args[:3], interrupted_publish, **kwargs)

    log.finish_query_memory_batch = interrupt
    await store.update_from_compression("a", log, use_deepseek_flash=True)
    published = path.read_bytes()
    assert len(json.loads(published)["records"]) == 2
    assert log.db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1
    log.finish_query_memory_batch = finish
    await store.update_from_compression("a", log, use_deepseek_flash=True)
    assert log.db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    assert path.read_bytes() == published
    log.db.close()


def test_source_must_match_owner_assistant_and_content(host):
    log = host["ChatLog"]()
    msg = log.append("a", "2026-02-01", "user", "A note")
    assert source_id("a", "demo", msg) == msg["id"]
    assert source_id("b", "demo", msg) is None
    assert source_id("a", "other", msg) is None
    assert source_id("a", "demo", dict(msg, content="Changed")) is None
    log.db.close()


def test_previews_redact_inline_image_and_bound_the_body(host):
    log = host["ChatLog"]()
    comp = ContextCompressor(log, host["FixtureGateway"](), "demo")
    image = "data:image/png;base64,abc123"
    body = "x" * 2000
    message = {"content": f"{image}\n[FILE CONTENT note]\n{body}\n[END FILE note]"}
    preview = comp._truncate_message_files(message)["content"]
    assert "abc123" not in preview and body not in preview
    assert "content truncated" in preview and body in message["content"]
    log.db.close()


@pytest.mark.asyncio
async def test_non_ascii_sources_round_trip_without_translation(host, tmp_path):
    # Generate distinct scripts to verify that storage and rendering preserve Unicode.
    value = "".join(map(chr, [0x410, 0x451, 0x1F680, 0x4E00, 0x301]))

    class Gateway:
        async def complete(self, call):
            assert value in call.prompt
            return ModelReply('{"record_ids":[],"histories":[]}')

    path = tmp_path / "store.json"
    host["create_profile"](path, {"content": value, "id": 1, "role": "user", "timestamp": "2026-02-01"})
    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)}).for_user("a")
    memory = await store.synthesize("What did I say?", "a")
    assert value in memory.context
    assert memory.provenance[0]["source_ids"] == [1]


@pytest.fixture
def pending(host, tmp_path):
    """A confirmed introduction followed by one new exchange in the queue."""
    log = host["ChatLog"]()
    path = tmp_path / "store.json"
    seed = log.append("a", "2026-04-01", "user", "I'm Mel.")
    host["create_profile"](path, seed)
    log.append("a", "2026-04-01", "assistant", "Hello!")
    log.append("a", "2026-04-02", "user", "My play opens on June 2.")
    log.save_l1_batch("a", "Summary", log.get_messages_without_aggregate("a"), None, False,
                      update_memory=True, previous_originals=[])
    yield log, path
    log.db.close()


@pytest.mark.asyncio
async def test_profile_only_recall_needs_the_new_record(host, pending):
    log, path = pending
    paths = {"a": str(path)}
    store = QueryMemoryStores(host["FixtureGateway"](), user_store_paths=paths).for_user("a")
    await store.update_from_compression("a", log, use_deepseek_flash=True)

    class Selector:
        def __init__(self, select):
            self.select = select

        async def complete(self, call):
            assert call.purpose == "memory_query_select"
            cards = json.loads(call.prompt)["memory_store"]["records"]
            added, = [card for card in cards if card["id"] != "intro"]
            return ModelReply(json.dumps({"record_ids": [added["id"]] if self.select else [], "histories": []}))

    for select in (True, False):
        fresh = QueryMemoryStores(Selector(select), user_store_paths=paths).for_user("a")
        result = await fresh.synthesize("When is opening night?", "a")
        assert result.path == "synthesized" and "Mel" in result.context
        assert ("June 2" in result.context) == select
        spans = [s for s in result.provenance if "June 2" in result.context[s["start"]:s["end"]]]
        assert [(s["kind"], s["source_ids"]) for s in spans] == ([("curated", [3])] if select else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["", "```json", "```"])
@pytest.mark.parametrize("dedicated", [True, False])
async def test_restore_and_change_archived_record(pending, fence, dedicated):
    from kinmem.profile_eviction import topic_id

    log, path = pending
    topic = {"records": [{"id": "date", "subject": "Mel", "field": "Opening night",
                          "value": "May 10", "status": "current", "dates": ["2026-03-05"],
                          "source_ids": ["db:77"]}], "tracks": []}
    key = topic_id(topic)
    payload = json.loads(path.read_bytes())
    payload["archive_topics"] = [{"id": key, "title": "Play", "dates": ["2026-03-05"]}]
    path.write_text(json.dumps(payload))
    path.with_suffix(".archive.json").write_text(json.dumps({"topics": {key: topic}, "entries": []}))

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

    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)}).for_user("a")
    await store.update_from_compression("a", log, use_deepseek_flash=dedicated)
    updated = json.loads(path.read_bytes())
    assert updated["archive_topics"] == []
    active, = [r for r in updated["records"] if r["id"] == "date"]
    old, = [r for r in updated["records"] if r.get("superseded_by") == "date"]
    assert active["value"] == "June 2" and active["source_ids"] == ["db:3"]
    assert old["value"] == "May 10" and old["status"] == "historical"
    assert log.db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["", '{"ids":[]}', '{"archive_topic_ids":null}',
                                  'prefix {"archive_topic_ids":[]}', '```json\n{"archive_topic_ids":[]}',
                                  '```json\n{"archive_topic_ids":[]}\n```\ntrailing text'])
async def test_invalid_archive_lookup_defers_without_calling_writer(pending, caplog, reply):
    log, path = pending
    payload = json.loads(path.read_bytes())
    payload["archive_topics"] = [{"id": "topic", "title": "Play"}]
    path.write_text(json.dumps(payload))
    calls = []

    class Gateway:
        async def complete(self, call):
            calls.append(call.purpose)
            return ModelReply(reply)

    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)}).for_user("a")
    for n in range(4):
        log.db.execute("UPDATE batches SET retry_after=0")
        await store.update_from_compression("a", log)
        assert log.db.execute("SELECT failures FROM batches").fetchone()[0] == n + 1
        assert log.next_query_memory_batch("a") is None
    assert calls == ["memory_archive_lookup"] * 4
    assert "rejected" not in caplog.text and "count_failure=True" in caplog.text
    assert json.loads(path.read_bytes()) == payload


@pytest.mark.asyncio
async def test_capacity_stall_is_visible_and_retry_does_not_repeat_model_calls(host, pending):
    log, path = pending
    snapshot = path.read_bytes()
    events, calls = [], []

    class Gateway(host["FixtureGateway"]):
        async def complete(self, call):
            calls.append(call.purpose)
            return await super().complete(call)

    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)},
                              events=lambda *a, **k: events.append((a, k))).for_user("a")
    store.MAX_ACTIVE_STORE_BYTES = len(snapshot) + 60
    for _ in range(2):
        log.db.execute("UPDATE batches SET retry_after=0")
        await store.update_from_compression("a", log)
        assert log.db.execute("SELECT failures FROM batches").fetchone()[0] == 0
        assert path.read_bytes() == snapshot
    assert calls == ["memory_profile_update"]
    assert events == [(("memory.profile", "deferred"), {
        "reason": "profile capacity", "batch_id": 1, "limit_bytes": store.MAX_ACTIVE_STORE_BYTES,
    })] * 2


@pytest.mark.asyncio
async def test_new_profile_and_locks_are_private(host, tmp_path):
    import os
    from stat import S_IMODE

    log = host["ChatLog"]()
    path = tmp_path / "store.json"
    old = os.umask(0)
    try:
        host["create_profile"](path, log.append("u", "2026-01-01", "user", "My name is Mel."))
        store = QueryMemoryStores(host["FixtureGateway"](), user_store_paths={"u": str(path)}).for_user("u")
        await store.update_from_compression("u", log)
        await store.compact_histories()
        with store._locked_store():
            pass
    finally:
        os.umask(old)
        log.db.close()
    assert len(list(tmp_path.glob("*.lock"))) == 3
    for item in tmp_path.iterdir():
        assert S_IMODE(item.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_context_only_survives_summary_search_and_deduplication(host, pending):
    log, path = pending
    log.db.execute("UPDATE messages SET memory_context_only=1 WHERE id=3")
    row, = log.search("a", "play")
    calls = {}

    class Gateway:
        async def complete(self, call):
            calls[call.purpose] = call
            if call.purpose == "memory_query_select":
                return ModelReply('{"record_ids":[],"histories":[]}')
            return ModelReply("Note")

    compressor = ContextCompressor(log, Gateway(), log.assistant_id)
    prepared = compressor._format_messages_for_compression(log.rows("SELECT * FROM messages ORDER BY id"))
    assert "User: I'm Mel." in prepared and "Assistant: Hello!" in prepared
    assert "Context only (unattributed): My play opens" in prepared
    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)}).for_user("a")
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
    log, path = pending
    before = path.read_bytes()

    class Gateway:
        async def complete(self, call):
            assert call.purpose == "memory_profile_update"
            return ModelReply(reply)

    store = QueryMemoryStores(Gateway(), user_store_paths={"a": str(path)}).for_user("a")
    await store.update_from_compression("a", log, use_deepseek_flash=True)
    assert log.db.execute("SELECT failures FROM batches").fetchone()[0] == 1
    assert before == path.read_bytes()


def test_seed_rejects_context_only_user_message(host, tmp_path):
    path = tmp_path / "store.json"
    with pytest.raises(ValueError):
        host["create_profile"](path, {"role": "user", "memory_context_only": True})
    assert not path.exists()
