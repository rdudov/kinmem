"""The reference profile store and concurrent writers of one user."""

import asyncio
import json
from pathlib import Path
import runpy
import sqlite3
import sys

import pytest

import kinmem.sqlite_store
from kinmem import ModelReply, ProfileConflict, QueryMemoryStores, SQLiteProfileStore
from kinmem.sqlite_store import MIN_SQLITE_VERSION

from conftest import chat_log, profile_store

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def intro(value="Mel"):
    return {"core_ids": ["intro"], "records": [{
        "id": "intro", "subject": "User", "field": "name", "value": value, "status": "current",
        "dates": ["2026-01-01"], "source_ids": ["db:1"]}], "tracks": []}


def test_running_sqlite_meets_the_declared_minimum(monkeypatch):
    assert sqlite3.sqlite_version_info >= MIN_SQLITE_VERSION
    monkeypatch.setattr(kinmem.sqlite_store.sqlite3, "sqlite_version_info", (3, 25, 3))
    with pytest.raises(RuntimeError, match="3.26.0"):
        profile_store()


def test_a_stale_version_is_rejected_and_writes_nothing():
    store = profile_store(intro())
    payload, version = store.load_profile("u")
    store.save_profile("u", intro("Rae"), version)
    with pytest.raises(ProfileConflict):
        store.save_profile("u", intro("Lee"), version, topics={"t": {"x": 1}}, compacted=[{"y": 2}])
    assert store.load_profile("u") == (intro("Rae"), version + 1)
    assert store.load_topics("u", ["t"]) == {}
    assert store.db.execute("SELECT COUNT(*) FROM kinmem_compacted_events").fetchone()[0] == 0
    with pytest.raises(ProfileConflict):
        store.save_profile("nobody", intro(), 1)


def test_a_topic_id_never_changes_its_content():
    store = profile_store(intro())
    payload, version = store.load_profile("u")
    store.save_profile("u", payload, version, topics={"t": {"x": 1}})
    store.save_profile("u", payload, version + 1, topics={"t": {"x": 1}})
    with pytest.raises(ValueError, match="collision"):
        store.save_profile("u", intro("Rae"), version + 2, topics={"t": {"x": 2}})
    assert store.load_profile("u") == (payload, version + 2)


def test_writes_commit_alone_or_with_the_open_transaction(tmp_path):
    path = tmp_path / "chat.sqlite3"
    store = SQLiteProfileStore(sqlite3.connect(path), "demo")
    reader = SQLiteProfileStore(sqlite3.connect(path), "demo")
    store.create_profile("u", intro())
    version = store.load_profile("u")[1]
    store.save_profile("u", intro("Rae"), version)
    assert reader.load_profile("u") == (intro("Rae"), version + 1)
    store.db.execute("CREATE TABLE host(x)")
    with pytest.raises(RuntimeError):
        with store.db:
            store.db.execute("INSERT INTO host VALUES (1)")     # opens the host transaction
            store.save_profile("u", intro("Lee"), version + 1)
            raise RuntimeError("host rolls back")
    assert reader.load_profile("u") == (intro("Rae"), version + 1)
    assert reader.db.execute("SELECT COUNT(*) FROM host").fetchone()[0] == 0
    store.db.close()
    reader.db.close()


@pytest.mark.skipif(sys.version_info < (3, 12), reason="autocommit attribute is new in 3.12")
def test_connections_that_never_commit_on_their_own_are_refused():
    with pytest.raises(ValueError):
        SQLiteProfileStore(sqlite3.connect(":memory:", autocommit=False), "demo")
    SQLiteProfileStore(sqlite3.connect(":memory:", autocommit=True), "demo")


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    return runpy.run_path(str(EXAMPLES / "sqlite_chat.py"))


def queue_one_batch(host, seed=None):
    log = chat_log()
    first = log.append("a", "user", "I'm Mel.", timestamp="2026-04-01")
    if seed is None:
        host["create_profile"](log.profiles, "a", first)
    else:
        log.profiles.create_profile("a", seed)
    log.append("a", "assistant", "Hello!", timestamp="2026-04-01")
    log.append("a", "user", "My play opens on June 2.", timestamp="2026-04-02")
    log.save_l1_batch("a", "Summary", log.get_messages_without_aggregate("a"), None, False,
                      update_memory=True, previous_originals=[])
    return log


def queue_state(log):
    return tuple(log.db.execute("SELECT COUNT(*), COALESCE(SUM(failures), 0) FROM kinmem_batches").fetchone())


class Writer:
    """Adds the opening night from the queued message; `during` runs while the model answers."""

    def __init__(self, during=None):
        self.during, self.calls = during, 0

    async def complete(self, call):
        assert call.purpose == "memory_profile_update"
        self.calls += 1
        if self.during:
            await self.during(self.calls)
        source = json.loads(call.prompt)["new_messages"][2]["id"]
        return ModelReply(json.dumps({"edits": [{"action": "add_record", "subject": "Mel", "field": "Opening night",
                                                 "text": "June 2", "sources": [source]}]}))


@pytest.mark.asyncio
async def test_two_workers_on_the_same_head_publish_one_edit(host):
    """Two processes (two registries) prepare the same head; one publishes, the other finds it done."""
    log = queue_one_batch(host)
    first_version = log.profiles.load_profile("a")[1]
    gateway = Writer(during=lambda _n: asyncio.sleep(0))
    workers = [QueryMemoryStores(gateway, log.profiles).for_user("a") for _ in range(2)]
    await asyncio.gather(*(worker.update_from_compression("a", log) for worker in workers))
    payload, version = log.profiles.load_profile("a")
    assert [r["value"] for r in payload["records"]] == ["I'm Mel.", "June 2"] and version == first_version + 1
    assert gateway.calls == 2 and queue_state(log) == (0, 0)
    log.db.close()


def long_story():
    timeline = [{"id": f"t-e{i}", "date": f"2026-01-{i + 1:02d}", "source_ids": [f"db:{i + 10}"],
                 "event": f"The user walked the long riverside path in Leeds, outing number {i}."}
                for i in range(24)]
    return {**intro("I'm Mel."), "tracks": [{"id": "t", "title": "Home", "timeline": timeline}]}


@pytest.mark.asyncio
async def test_compaction_during_batch_preparation_neither_loses_nor_fails_the_batch(host):
    """External run, 2044 G.1: compaction rewrote the profile while the next batch was prepared."""
    log = queue_one_batch(host, seed=long_story())

    class Compactor:
        async def complete(self, call):
            assert call.purpose == "memory_history_compaction"
            chunks = json.loads(call.prompt)["chunks"]
            return ModelReply(json.dumps({"summaries": [
                {"chunk": chunk["chunk"], "text": "The user often walked by the river."} for chunk in chunks]}))

    other = QueryMemoryStores(Compactor(), log.profiles).for_user("a")   # another process
    other.MAX_ACTIVE_STORE_BYTES = other._active_bytes(long_story())
    reports = []

    async def compact_first_time(n):
        if n == 1:
            reports.append(await other.compact_histories())

    writer = Writer(during=compact_first_time)
    await QueryMemoryStores(writer, log.profiles).for_user("a").update_from_compression("a", log)
    assert reports[0]["status"] == "compacted"
    payload, _ = log.profiles.load_profile("a")
    assert [r["value"] for r in payload["records"]] == ["I'm Mel.", "June 2"]
    assert any(event["id"] == "t-s01" for event in payload["tracks"][0]["timeline"])
    assert writer.calls == 2 and queue_state(log) == (0, 0)
    log.db.close()


@pytest.mark.asyncio
async def test_a_profile_that_keeps_changing_is_reported_but_never_counted_or_dropped(host, caplog):
    """External run, 2044 G.1: conflicts with another writer must not use up the batch's failures."""
    log = queue_one_batch(host)

    async def rewrite(_n):
        payload, version = log.profiles.load_profile("a")
        log.profiles.save_profile("a", payload, version)

    writer = Writer(during=rewrite)
    events = []
    store = QueryMemoryStores(writer, log.profiles, events=lambda *a, **k: events.append((a, k))).for_user("a")
    rounds = store.settings.max_failures + 1
    for _ in range(rounds):
        with log.db:
            log.db.execute("UPDATE kinmem_batches SET retry_at=0")
        await store.update_from_compression("a", log)
        assert queue_state(log) == (1, 0) and log.next_query_memory_batch("a") is None
    assert writer.calls == rounds * store.PROFILE_CONFLICT_ATTEMPTS
    assert [r["id"] for r in log.profiles.load_profile("a")[0]["records"]] == ["intro"]
    assert events == [(("memory.profile", "deferred"),
                       {"batch_id": 1, "reason": "conflict", "failures": 0, "counted": False})] * rounds
    assert caplog.text.count("deferred: conflict 3 times in a row") == rounds
    writer.during = None
    with log.db:
        log.db.execute("UPDATE kinmem_batches SET retry_at=0")
    await store.update_from_compression("a", log)
    assert queue_state(log) == (0, 0)
    log.db.close()
