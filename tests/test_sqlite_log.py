"""The reference log's writes are atomic in every connection mode it accepts."""

import sqlite3
import sys

import pytest

from kinmem import SQLiteConversationLog, SQLiteProfileStore

MODES = {"default": {}, "isolation_level_none": {"isolation_level": None}}
if sys.version_info >= (3, 12):
    MODES["autocommit_true"] = {"autocommit": True}
modes = pytest.mark.parametrize("mode", MODES.values(), ids=MODES.keys())


def summarize(log, n):
    log.append("u", "user", f"Note {n}")
    return log.save_l1_batch("u", f"Summary {n}", log.get_messages_without_aggregate("u"), None, False,
                             update_memory=True, previous_originals=[])


def counts(db):
    return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("kinmem_messages", "kinmem_summaries", "kinmem_batches", "kinmem_profiles")}


@modes
def test_ordinary_batches_follow_one_another_and_survive_reopening(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    store.create_profile("u", {"records": []})
    for n in range(2):
        summarize(log, n)
        batch, rows = log.next_query_memory_batch("u")
        _, version = store.load_profile("u")
        assert log.finish_query_memory_batch("u", batch, rows,
                                             lambda: store.save_profile("u", {"records": [], "step": n}, version))
        assert not db.in_transaction
    db.close()   # no commit here: what is not committed by kinmem is lost

    reopened = sqlite3.connect(path)
    assert counts(reopened) == {"kinmem_messages": 2, "kinmem_summaries": 2, "kinmem_batches": 0, "kinmem_profiles": 1}
    assert SQLiteProfileStore(reopened, "demo").load_profile("u")[0]["step"] == 1
    assert reopened.execute("SELECT COUNT(*) FROM kinmem_messages WHERE aggregate_id IS NULL").fetchone() == (0,)


@modes
def test_a_stale_batch_rolls_back_whole(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log = SQLiteConversationLog(db, "demo")
    SQLiteProfileStore(db, "demo")
    first = log.append("u", "user", "One source")
    row, = log.get_messages_without_aggregate("u")
    with pytest.raises(RuntimeError, match="stale"):
        log.save_l1_batch("u", "Summary", [row, {**row, "id": 999}], None, False, update_memory=True,
                          previous_originals=[])
    assert not db.in_transaction
    db.close()

    reopened = sqlite3.connect(path)
    assert counts(reopened) == {"kinmem_messages": 1, "kinmem_summaries": 0, "kinmem_batches": 0, "kinmem_profiles": 0}
    assert reopened.execute("SELECT aggregate_id FROM kinmem_messages WHERE id=?", (first["id"],)).fetchone() == (None,)


@modes
def test_a_failed_publish_keeps_the_batch_and_the_old_profile(tmp_path, mode):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path, **mode)
    log, store = SQLiteConversationLog(db, "demo"), SQLiteProfileStore(db, "demo")
    store.create_profile("u", {"records": [], "step": "old"})
    summarize(log, 0)
    batch, rows = log.next_query_memory_batch("u")
    _, version = store.load_profile("u")

    def publish():
        store.save_profile("u", {"records": [], "step": "new"}, version)
        raise OSError("disk full")

    with pytest.raises(OSError):
        log.finish_query_memory_batch("u", batch, rows, publish)
    assert not db.in_transaction
    db.close()

    reopened = sqlite3.connect(path)
    assert counts(reopened)["kinmem_batches"] == 1
    assert SQLiteProfileStore(reopened, "demo").load_profile("u")[0]["step"] == "old"


@modes
def test_a_write_inside_the_callers_transaction_commits_and_rolls_back_with_it(mode):
    db = sqlite3.connect(":memory:", **mode)
    log = SQLiteConversationLog(db, "demo")
    db.execute("BEGIN")
    log.append("u", "user", "Kept only if the caller commits")
    assert db.in_transaction
    db.execute("ROLLBACK")
    assert counts_of(db) == 0
    db.execute("BEGIN")
    log.append("u", "user", "Committed by the caller")
    db.execute("COMMIT")
    assert counts_of(db) == 1


def counts_of(db):
    return db.execute("SELECT COUNT(*) FROM kinmem_messages").fetchone()[0]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="autocommit attribute is Python 3.12+")
def test_a_connection_that_always_holds_a_transaction_is_refused():
    with pytest.raises(ValueError):
        SQLiteConversationLog(sqlite3.connect(":memory:", autocommit=False), "demo")
