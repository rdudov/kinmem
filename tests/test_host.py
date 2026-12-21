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
    first = log.append("a", "2026-01-01", "user", "I'm Mel. My play opens on June 2.")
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
